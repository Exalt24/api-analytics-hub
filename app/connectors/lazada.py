"""Lazada Open Platform connector: orders per day, by the creation time.

A connector behind the contract in `base.py` for a marketplace. It reads `GetOrders` (`/orders/get`, offset paging) and `GetMultipleOrderItems`
(`/orders/items/get`, up to 50 orders) and writes the six daily figures described in marketplace_common.py. It has only run against the stand-in
server in `lazada_fake.py`: no Lazada seller account or app is held. Every fact about the calls, with the saved page it came from and what is
not confirmed, is in docs/MARKETPLACE_SOURCES.md.

THE SIGNATURE. Every call carries `app_key`, `timestamp` (milliseconds, within 7200 seconds of UTC), `sign_method=sha256` and `sign`; an API call also
carries `access_token`. `sign` is the UPPERCASE hex HMAC-SHA256, keyed with the app secret, of the API path followed by every other parameter sorted by
name as `name` + `value`, with no separators. The saved page gives a worked example (`/order/get`, with the example app secret printed there) whose answer
`4190D32361CF...` the tests reproduce.

THE TOKENS. `/auth/token/refresh` on the auth host (https://auth.lazada.com/rest) turns the refresh token into a new access token, a new refresh token and
their lifetimes in seconds. This connector keeps both in memory, refreshes once when Lazada answers `IllegalAccessToken`, repeats the call once, and
hands every new pair to `on_tokens`. `IllegalRefreshToken` means the seller must authorise again and is `AuthRevoked`.

ERRORS COME IN A 200. Lazada answers `{"code": "0", ...}` on success and `{"code": "IllegalAccessToken", "type": "ISV", "message": ...}` otherwise, so a
call is judged by the body's `code`, then by the HTTP status.

THE WINDOW. `created_after` and `created_before` are ISO 8601 with an offset ("YYYY-MM-DDTHH:mm:ss+HH:MM"); the page calls both "before or on", so the window
ends one second early and an order is kept only if its own `created_at` falls in the window. Orders are sorted by `created_at` ascending and paged by
`offset` and `limit` (at most 100) until `offset` reaches `countTotal`.

MONEY AND UNITS. The order answer holds no currency, so every order's items are read: one row per unit, each with a `status`, a `paid_price` and a
`currency`. An order whose items are all `canceled` is a cancelled order, one whose items are all `unpaid` is left out, and any other order counts with
the units and `paid_price` of its items that are neither canceled nor unpaid. The `paid_price` of an item that is `returned` is the refund.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, AsyncIterator, Callable, Mapping

import httpx

from app.crypto import Secret

from .base import AuthExpired, AuthRevoked, Connector, FetchResult, ProtectedDataDenied, UpstreamBroken
from .common import Retrier, Retry, minor_units, retry_after, whole_number
from .marketplace_common import Tally, epoch, window_bounds

AUTH_HOST = "https://auth.lazada.com/rest"
#: The production endpoints from the saved "Call API with HTTP requests" page.
HOSTS = {
    "sg": "https://api.lazada.sg/rest",
    "th": "https://api.lazada.co.th/rest",
    "my": "https://api.lazada.com.my/rest",
    "vn": "https://api.lazada.vn/rest",
    "ph": "https://api.lazada.com.ph/rest",
    "id": "https://api.lazada.co.id/rest",
}
SUPPORTED = frozenset({"orders", "cancelled_orders", "units_sold", "gross_sales", "refunds", "net_sales"})
PAGE_SIZE = 100
#: GetMultipleOrderItems: "No more than 50 at a time".
ITEMS_BATCH = 50
MAX_PAGES = 1000
TOKEN_SKEW_SECONDS = 300
CANCELLED = "canceled"
UNPAID = "unpaid"
#: Item statuses whose paid price has gone back to the buyer.
RETURNED = frozenset({"returned", "shipped_back_success"})

_KEY_RE = re.compile(r"^[0-9A-Za-z_-]{3,40}$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")


def sign(app_secret: str, api_path: str, params: Mapping[str, str]) -> str:
    """The documented signature: HMAC-SHA256 over api path + sorted name/value pairs, hex, uppercase, keyed with the app secret."""
    text = api_path + "".join("%s%s" % (k, params[k]) for k in sorted(params) if k != "sign" and params[k] not in (None, ""))
    return hmac.new(app_secret.encode(), text.encode(), hashlib.sha256).hexdigest().upper()


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def _parse_created(text: Any, ident: str) -> datetime:
    if not isinstance(text, str) or not text:
        raise UpstreamBroken("order %s has no created_at" % ident)
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise UpstreamBroken("order %s has a created_at that is not ISO 8601" % ident) from None
    if moment.tzinfo is None:
        raise UpstreamBroken("order %s has a created_at with no offset" % ident)
    return moment.astimezone(timezone.utc)


class LazadaConnector(Connector):
    platform = "lazada"
    supported_metrics = SUPPORTED

    def __init__(
        self,
        *,
        app_key: str,
        app_secret: str,
        country: str,
        access_token: str,
        refresh_token: str,
        access_token_expires_at: int | None = None,
        base_url: str | None = None,
        auth_url: str = AUTH_HOST,
        client: httpx.AsyncClient | None = None,
        retrier: Retrier | None = None,
        clock: Callable[[], datetime] | None = None,
        on_tokens: Callable[[dict], None] | None = None,
        **retry_options: Any,
    ):
        country = (country or "").strip().lower()
        if country not in HOSTS and base_url is None:
            raise ValueError("country must be one of %s" % ", ".join(sorted(HOSTS)))
        if not isinstance(app_key, str) or not _KEY_RE.match(app_key.strip()):
            raise ValueError("app_key must be the key from the Open Platform console")
        for name, value in (("app_secret", app_secret), ("access_token", access_token), ("refresh_token", refresh_token)):
            if not isinstance(value, str) or not value.strip():
                raise ValueError("%s is required" % name)
        self.app_key = app_key.strip()
        self.country = country
        self._secret = Secret(app_secret.strip())
        self._access = Secret(access_token.strip())
        self._refresh = Secret(refresh_token.strip())
        self._expires_at = access_token_expires_at
        self._base = (base_url or HOSTS[country]).rstrip("/")
        self._auth_url = auth_url.rstrip("/")
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=30.0)
        self._retrier = retrier or Retrier(**retry_options)
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._on_tokens = on_tokens
        self._lock = asyncio.Lock()
        self.refresh_count = 0
        self.degraded_metrics: set[str] = set()

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, **kwargs: Any) -> "LazadaConnector":
        """Build from LAZADA_APP_KEY, LAZADA_APP_SECRET, LAZADA_COUNTRY, LAZADA_ACCESS_TOKEN and LAZADA_REFRESH_TOKEN."""
        env = os.environ if env is None else env
        names = ("LAZADA_APP_KEY", "LAZADA_APP_SECRET", "LAZADA_COUNTRY", "LAZADA_ACCESS_TOKEN", "LAZADA_REFRESH_TOKEN")
        missing = [n for n in names if not env.get(n)]
        if missing:
            raise ValueError("set %s in the environment" % " and ".join(missing))
        for var, key in (("LAZADA_API_BASE_URL", "base_url"), ("LAZADA_AUTH_URL", "auth_url")):
            if env.get(var):
                kwargs.setdefault(key, env[var])
        return cls(app_key=env[names[0]], app_secret=env[names[1]], country=env[names[2]], access_token=env[names[3]], refresh_token=env[names[4]], **kwargs)

    def __repr__(self) -> str:
        return "LazadaConnector(app_key=%r, country=%r, base_url=%r)" % (self.app_key, self.country, self._base)

    @property
    def external_account(self) -> str:
        return "%s:%s" % (self.app_key, self.country)

    @property
    def refresh_token_in_use(self) -> str:
        return self._refresh.reveal()

    def rotated_credentials(self) -> dict[str, str]:
        return {"access_token": self._access.reveal(), "refresh_token": self._refresh.reveal()}

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    # ------------------------------------------------------------------ classification

    def _classify(self, response: httpx.Response) -> Retry | None:
        http = response.status_code
        if http == 429:
            return Retry(retry_after(response), "HTTP 429")
        if http >= 500:
            return Retry(retry_after(response), "HTTP %d" % http)
        try:
            body = json.loads(response.text)
        except ValueError:
            raise UpstreamBroken("Lazada answered with a body that is not JSON (HTTP %d)" % http) from None
        if not isinstance(body, dict):
            raise UpstreamBroken("Lazada answered with %s, not an object" % type(body).__name__)
        code = str(body.get("code", ""))
        if code == "0":
            return None
        if code == "IllegalAccessToken":
            raise AuthExpired("Lazada refused the access token")
        if code in ("IllegalRefreshToken", "AUTH_TYPE_UNSUPPORTED"):
            raise AuthRevoked("Lazada refused the refresh token (%s)" % code)
        if code in ("IncompleteSignature", "InvalidSignature", "SellerNotVerified", "InvalidAppKey"):
            raise AuthRevoked("Lazada refused the credentials (%s)" % code)
        if code == "ApiCallLimit":
            return Retry(retry_after(response), code)
        raise UpstreamBroken("Lazada refused the request (code %s)" % (code[:40] or "none"))

    def _classify_refresh(self, response: httpx.Response) -> Retry | None:
        try:
            return self._classify(response)
        except AuthExpired:
            raise AuthRevoked("Lazada refused the refresh token") from None

    # ------------------------------------------------------------------ transport and tokens

    def _stamp_ms(self) -> str:
        return str(epoch(self._clock()) * 1000)

    async def _renew(self, stale: str) -> None:
        async with self._lock:
            if self._access.reveal() != stale:
                return

            async def send() -> httpx.Response:
                params = {"app_key": self.app_key, "timestamp": self._stamp_ms(), "sign_method": "sha256", "refresh_token": self._refresh.reveal()}
                params["sign"] = sign(self._secret.reveal(), "/auth/token/refresh", params)
                return await self._client.get(self._auth_url + "/auth/token/refresh", params=params)

            response, _, _ = await self._retrier.run(send, self._classify_refresh)
            data = json.loads(response.text)
            access, refresh, lifetime = data.get("access_token"), data.get("refresh_token"), data.get("expires_in")
            if not isinstance(access, str) or not access or not isinstance(refresh, str) or not refresh:
                raise UpstreamBroken("the Lazada token refresh returned no token pair")
            if isinstance(lifetime, bool) or not isinstance(lifetime, (int, str)) or not str(lifetime).isdigit() or int(lifetime) <= 0:
                raise UpstreamBroken("the Lazada token refresh returned no expires_in")
            self._access, self._refresh = Secret(access), Secret(refresh)
            self._expires_at = epoch(self._clock()) + int(lifetime)
            self.refresh_count += 1
            if self._on_tokens is not None:
                self._on_tokens({"access_token": access, "refresh_token": refresh, "access_token_expires_at": self._expires_at})
            await self.keep_now()

    async def _get(self, api_path: str, params: Mapping[str, str]) -> tuple[Any, int, int]:
        """One signed API call. A refused access token is renewed once and the call repeated once."""
        if self._expires_at is not None and epoch(self._clock()) >= self._expires_at - TOKEN_SKEW_SECONDS:
            await self._renew(self._access.reveal())
        for attempt in range(2):
            stale = self._access.reveal()
            try:
                return await self._get_once(api_path, params)
            except AuthExpired:
                if attempt == 1:
                    raise
                await self._renew(stale)
        raise AssertionError("unreachable")  # pragma: no cover

    async def _get_once(self, api_path: str, params: Mapping[str, str]) -> tuple[Any, int, int]:
        async def send() -> httpx.Response:
            query = {**params, "app_key": self.app_key, "timestamp": self._stamp_ms(), "sign_method": "sha256", "access_token": self._access.reveal()}
            query["sign"] = sign(self._secret.reveal(), api_path, query)
            return await self._client.get(self._base + api_path, params=query)

        response, calls, waits = await self._retrier.run(send, self._classify)
        return json.loads(response.text, parse_float=Decimal), calls, waits

    # ------------------------------------------------------------------ public

    async def verify(self) -> str:
        data, _, _ = await self._get("/seller/get", {})
        seller = data.get("data") if isinstance(data, dict) else None
        if not isinstance(seller, dict):
            raise UpstreamBroken("the seller/get answer has no data")
        if str(seller.get("status", "ACTIVE")).upper() != "ACTIVE":
            raise ProtectedDataDenied("the Lazada seller account is %s" % seller.get("status"))
        return "Lazada seller %s (%s)" % (seller.get("name") or seller.get("seller_id") or "unnamed", self.country or "custom host")

    async def _orders(self, start: datetime, end: datetime, counters: list[int]) -> list[dict]:
        found: list[dict] = []
        seen: set[str] = set()
        offset = 0
        for _ in range(MAX_PAGES):
            params = {"created_after": _iso(start), "created_before": _iso(end - timedelta(seconds=1)), "sort_by": "created_at", "sort_direction": "ASC",
                      "offset": str(offset), "limit": str(PAGE_SIZE)}
            data, calls, waits = await self._get("/orders/get", params)
            counters[0] += calls
            counters[1] += waits
            body = data.get("data") if isinstance(data, dict) else None
            orders = body.get("orders") if isinstance(body, dict) else None
            if not isinstance(orders, list):
                raise UpstreamBroken("the /orders/get answer has no data.orders list")
            total = whole_number(body.get("countTotal"), "countTotal")
            for order in orders:
                ident = str(order.get("order_id") or "") if isinstance(order, dict) else ""
                if not ident:
                    raise UpstreamBroken("an order has no order_id")
                if ident in seen:
                    raise UpstreamBroken("order %s appears twice" % ident)
                seen.add(ident)
                found.append(order)
            offset += len(orders)
            if not orders or offset >= total:
                return found
        raise UpstreamBroken("more than %d pages in one window" % MAX_PAGES)

    def _add(self, order: dict, items: Any, start: datetime, end: datetime, tally: Tally) -> None:
        ident = str(order["order_id"])
        placed = _parse_created(order.get("created_at"), ident)
        if not start <= placed < end:
            raise UpstreamBroken("order %s was created at %s, outside the window" % (ident, placed.isoformat()))
        if not isinstance(items, list) or not items:
            raise UpstreamBroken("order %s has no order_items" % ident)
        day = placed.date()
        statuses = []
        units, gross, refund, currency = 0, 0, 0, None
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("status"), str) or not item["status"]:
                raise UpstreamBroken("an item of order %s has no status" % ident)
            status = item["status"]
            statuses.append(status)
            if status in (CANCELLED, UNPAID):
                continue
            cur = item.get("currency")
            if not isinstance(cur, str) or not _CURRENCY_RE.match(cur):
                raise UpstreamBroken("an item of order %s has no currency" % ident)
            if currency is not None and cur != currency:
                raise UpstreamBroken("order %s names two currencies" % ident)
            currency = cur
            paid = minor_units(item.get("paid_price"), cur, "paid_price of order %s" % ident)
            units += 1
            gross += paid
            if status in RETURNED:
                refund += paid
        if all(s == CANCELLED for s in statuses):
            tally.add(day, counted=False, cancelled=True)
        elif all(s == UNPAID for s in statuses):
            return
        else:
            tally.add(day, counted=True, cancelled=False, units=units, gross=gross, refunds=refund, currency=currency)

    async def fetch(self, *, window_start: date, window_end: date, cursor: str | None = None) -> AsyncIterator[FetchResult]:
        """The six daily figures for [window_start, window_end), written once the whole window is read.

        There is no resume cursor (a day needs every order of that day), so a cursor passed in is refused rather than ignored.
        """
        start, end = window_bounds(window_start, window_end)
        if cursor:
            raise ValueError("the Lazada connector issues no cursor, so none can be resumed")
        counters = [0, 0]
        orders = await self._orders(start, end, counters)
        tally = Tally(window_start, window_end, with_refunds=True)
        for i in range(0, len(orders), ITEMS_BATCH):
            batch = orders[i:i + ITEMS_BATCH]
            ids = [str(o["order_id"]) for o in batch]
            data, calls, waits = await self._get("/orders/items/get", {"order_ids": "[" + ",".join(ids) + "]"})
            counters[0] += calls
            counters[1] += waits
            rows = data.get("data") if isinstance(data, dict) else None
            if not isinstance(rows, list):
                raise UpstreamBroken("the /orders/items/get answer has no data list")
            by_id = {str(r.get("order_id")): r.get("order_items") for r in rows if isinstance(r, dict)}
            if set(by_id) != set(ids) or len(rows) != len(ids):
                raise UpstreamBroken("/orders/items/get did not return exactly the %d orders asked for" % len(ids))
            for order in batch:
                self._add(order, by_id[str(order["order_id"])], start, end, tally)
        raw = {"source": "orders/get", "country": self.country}
        yield FetchResult(points=tally.points(raw), cursor=None, api_calls=counters[0], throttle_waits=counters[1])
