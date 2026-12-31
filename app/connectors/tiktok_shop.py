"""TikTok Shop Partner API connector: orders per day, by the creation time.

A connector behind the contract in `base.py` for a marketplace. It reads Get Order List (`POST /order/202309/orders/search`, `page_token` paging) and
writes the daily figures described in marketplace_common.py, except refunds and net sales: the saved order pages carry no refunded amount, so those two
are not claimed. Its `verify()` calls Get Authorized Shops and Search Products (`POST /product/202502/products/search`). It has only run against the
stand-in server in `tiktok_shop_fake.py`: no TikTok Shop seller account or partner app is held. Every fact about the calls, with the saved page it came
from and what is not confirmed, is in docs/MARKETPLACE_SOURCES.md.

THE SIGNATURE. Every call carries `app_key`, `timestamp` (seconds, from 5 minutes before to 30 seconds after now) and `sign` in the query, and the
access token in the `x-tts-access-token` header (never in the signed string). `sign` is the lowercase hex HMAC-SHA256, keyed with the app secret, of:
the app secret, the path, every query parameter except `sign` and `access_token` sorted by name as `name` + `value`, the EXACT request body bytes (unless the
content type is multipart/form-data), and the app secret again. The saved page gives a worked example (`/authorization/202309/shops`, with the example app secret printed there)
whose answer `b596b73e0cc6...` the tests reproduce. The body is built once as compact JSON and the same bytes are signed and sent.

THE TOKENS. The access token lasts 7 days (the answer carries the absolute expiry, `access_token_expire_in`). `GET https://auth.tiktok-shops.com/api/v2/token/refresh`
takes `app_key`, `app_secret`, `refresh_token` and `grant_type=refresh_token` in the query (the page says so, so the secret travels in a URL and no URL is ever put in
an error or a log line here). This connector refreshes once when the access token is refused (105002, or 36009004 with an access token header message), repeats
the call once, and hands every new pair to `on_tokens`.

THE WINDOW. `create_time_ge` is "on or after" and `create_time_lt` is "before", Unix seconds, so a day is exactly [midnight UTC, next midnight UTC) and no
second is lost or doubled. Orders are paged by `page_size` (1 to 100) and `next_page_token`, sorted by create_time ascending.

STATUS AND UNITS. UNPAID orders are left out and CANCELLED orders are counted apart. `payment.total_amount` is "Buyer paid total amount" in `payment.currency`.
The Order API overview says each single item in a line has its own order line item id, so the units of an order are its line items whose `display_status` is not CANCELLED.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import re
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, AsyncIterator, Callable, Mapping
from urllib.parse import urlsplit

import httpx

from app.crypto import Secret

from .base import AuthExpired, AuthRevoked, Connector, FetchResult, ProtectedDataDenied, UpstreamBroken
from .common import Retrier, Retry, minor_units, retry_after, whole_number
from .marketplace_common import Tally, epoch, window_bounds

API_HOST = "https://open-api.tiktokglobalshop.com"
AUTH_HOST = "https://auth.tiktok-shops.com"
SUPPORTED = frozenset({"orders", "cancelled_orders", "units_sold", "gross_sales"})
PAGE_SIZE = 100
MAX_PAGES = 1000
TOKEN_SKEW_SECONDS = 600
PATH_ORDERS = "/order/202309/orders/search"
PATH_PRODUCTS = "/product/202502/products/search"
PATH_SHOPS = "/authorization/202309/shops"

_KEY_RE = re.compile(r"^[0-9A-Za-z]{3,40}$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")


def sign(app_secret: str, path: str, query: Mapping[str, str], body: bytes = b"") -> str:
    """The documented signature. `query` may hold `sign` and `access_token`: both are left out here."""
    keys = sorted(k for k in query if k not in ("sign", "access_token"))
    text = app_secret.encode() + path.encode() + "".join("%s%s" % (k, query[k]) for k in keys).encode() + body + app_secret.encode()
    return hmac.new(app_secret.encode(), text, hashlib.sha256).hexdigest()


class TikTokShopConnector(Connector):
    platform = "tiktok_shop"
    supported_metrics = SUPPORTED

    def __init__(
        self,
        *,
        app_key: str,
        app_secret: str,
        shop_cipher: str,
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
        if not isinstance(app_key, str) or not _KEY_RE.match(app_key.strip()):
            raise ValueError("app_key must be the key from the Partner Center app page")
        for name, value in (("app_secret", app_secret), ("shop_cipher", shop_cipher), ("access_token", access_token), ("refresh_token", refresh_token)):
            if not isinstance(value, str) or not value.strip():
                raise ValueError("%s is required" % name)
        self.app_key = app_key.strip()
        self.shop_cipher = shop_cipher.strip()
        self._secret = Secret(app_secret.strip())
        self._access = Secret(access_token.strip())
        self._refresh = Secret(refresh_token.strip())
        self._expires_at = access_token_expires_at
        self._base = (base_url or API_HOST).rstrip("/")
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
    def from_env(cls, env: Mapping[str, str] | None = None, **kwargs: Any) -> "TikTokShopConnector":
        """Build from TIKTOK_SHOP_APP_KEY, _APP_SECRET, _SHOP_CIPHER, _ACCESS_TOKEN and _REFRESH_TOKEN."""
        env = os.environ if env is None else env
        names = ("TIKTOK_SHOP_APP_KEY", "TIKTOK_SHOP_APP_SECRET", "TIKTOK_SHOP_SHOP_CIPHER", "TIKTOK_SHOP_ACCESS_TOKEN", "TIKTOK_SHOP_REFRESH_TOKEN")
        missing = [n for n in names if not env.get(n)]
        if missing:
            raise ValueError("set %s in the environment" % " and ".join(missing))
        for var, key in (("TIKTOK_SHOP_API_BASE_URL", "base_url"), ("TIKTOK_SHOP_AUTH_URL", "auth_url")):
            if env.get(var):
                kwargs.setdefault(key, env[var])
        return cls(app_key=env[names[0]], app_secret=env[names[1]], shop_cipher=env[names[2]], access_token=env[names[3]], refresh_token=env[names[4]], **kwargs)

    def __repr__(self) -> str:
        return "TikTokShopConnector(app_key=%r, base_url=%r)" % (self.app_key, self._base)

    @property
    def external_account(self) -> str:
        return self.shop_cipher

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
        try:
            body = json.loads(response.text)
        except ValueError:
            body = None
        code = body.get("code") if isinstance(body, dict) else None
        message = str(body.get("message") or "").lower() if isinstance(body, dict) else ""
        if http == 429 or code == 36009002:
            # "If either HTTP status 429 or business code 36009002 appears, handle the response as a throttling event."
            return Retry(retry_after(response), "rate limited")
        if http in (502, 503, 504) or http >= 500 or code in (36009003, 36009007, 10006402):
            return Retry(retry_after(response), "HTTP %d / code %s" % (http, code))
        if body is None or not isinstance(body, dict):
            raise UpstreamBroken("TikTok Shop answered with a body that is not a JSON object (HTTP %d)" % http)
        if code == 0:
            return None
        if code == 105002 or (code == 36009004 and ("access_token header is invalid" in message or "x-tts-access-token header is invalid" in message)):
            raise AuthExpired("TikTok Shop refused the access token (code %s)" % code)
        if code in (106001, 105005, 101000, 36009033, 36004004) or (code == 36009004 and ("signature" in message or "app_key" in message)):
            raise AuthRevoked("TikTok Shop refused the credentials or scope (code %s)" % code)
        if code == 36009004 and "timestamp" in message:
            raise UpstreamBroken("TikTok Shop refused the timestamp: check this host's clock (code 36009004)")
        raise UpstreamBroken("TikTok Shop refused the request (code %s)" % code)

    def _classify_refresh(self, response: httpx.Response) -> Retry | None:
        try:
            return self._classify(response)
        except AuthExpired:
            raise AuthRevoked("TikTok Shop refused the refresh token") from None

    # ------------------------------------------------------------------ transport and tokens

    def _now(self) -> int:
        return epoch(self._clock())

    async def _renew(self, stale: str) -> None:
        async with self._lock:
            if self._access.reveal() != stale:
                return

            async def send() -> httpx.Response:
                query = {"app_key": self.app_key, "app_secret": self._secret.reveal(), "refresh_token": self._refresh.reveal(), "grant_type": "refresh_token"}
                return await self._client.get(self._auth_url + "/api/v2/token/refresh", params=query)

            response, _, _ = await self._retrier.run(send, self._classify_refresh)
            data = json.loads(response.text).get("data")
            if not isinstance(data, dict):
                raise UpstreamBroken("the TikTok Shop token refresh returned no data")
            access, refresh, expires = data.get("access_token"), data.get("refresh_token"), data.get("access_token_expire_in")
            if not isinstance(access, str) or not access or not isinstance(refresh, str) or not refresh:
                raise UpstreamBroken("the TikTok Shop token refresh returned no token pair")
            if isinstance(expires, bool) or not isinstance(expires, int) or expires <= self._now():
                raise UpstreamBroken("the TikTok Shop token refresh returned no usable access_token_expire_in")
            self._access, self._refresh, self._expires_at = Secret(access), Secret(refresh), expires
            self.refresh_count += 1
            if self._on_tokens is not None:
                self._on_tokens({"access_token": access, "refresh_token": refresh, "access_token_expires_at": expires})
            await self.keep_now()

    async def _call(self, method: str, path: str, query: Mapping[str, str], body: Mapping[str, Any] | None = None, *, shop: bool = True) -> tuple[dict, int, int]:
        """One signed call. A refused access token is renewed once and the call repeated once."""
        if self._expires_at is not None and self._now() >= self._expires_at - TOKEN_SKEW_SECONDS:
            await self._renew(self._access.reveal())
        for attempt in range(2):
            stale = self._access.reveal()
            try:
                return await self._call_once(method, path, query, body, shop)
            except AuthExpired:
                if attempt == 1:
                    raise
                await self._renew(stale)
        raise AssertionError("unreachable")  # pragma: no cover

    async def _call_once(self, method: str, path: str, query: Mapping[str, str], body: Mapping[str, Any] | None, shop: bool) -> tuple[dict, int, int]:
        payload = json.dumps(body, separators=(",", ":")).encode() if body is not None else b""

        async def send() -> httpx.Response:
            q = {**query, "app_key": self.app_key, "timestamp": str(self._now())}
            if shop:
                q["shop_cipher"] = self.shop_cipher
            q["sign"] = sign(self._secret.reveal(), path, q, payload)
            headers = {"content-type": "application/json", "x-tts-access-token": self._access.reveal()}
            return await self._client.request(method, self._base + path, params=q, content=payload or None, headers=headers)

        response, calls, waits = await self._retrier.run(send, self._classify)
        return json.loads(response.text, parse_float=Decimal), calls, waits

    # ------------------------------------------------------------------ public

    async def verify(self) -> str:
        """Get Authorized Shops (is the cipher one of them) and Search Products with a page of one (is the product scope held)."""
        data, _, _ = await self._call("GET", PATH_SHOPS, {}, shop=False)
        shops = (data.get("data") or {}).get("shops")
        if not isinstance(shops, list):
            raise UpstreamBroken("the Get Authorized Shops answer has no data.shops list")
        mine = next((s for s in shops if isinstance(s, dict) and s.get("cipher") == self.shop_cipher), None)
        if mine is None:
            raise ProtectedDataDenied("the shop cipher is not among the shops this token is authorised for")
        products, _, _ = await self._call("POST", PATH_PRODUCTS, {"page_size": "1"}, {"status": "ALL"})
        total = (products.get("data") or {}).get("total_count")
        return "TikTok Shop %s (%s), %s products" % (mine.get("name") or mine.get("code") or "unnamed", mine.get("region") or "region unknown",
                                                    total if isinstance(total, int) else "an unknown number of")

    def _add(self, order: Any, start: datetime, end: datetime, seen: set[str], tally: Tally) -> None:
        if not isinstance(order, dict):
            raise UpstreamBroken("an order is %s, not an object" % type(order).__name__)
        ident = order.get("id")
        if not isinstance(ident, str) or not ident:
            raise UpstreamBroken("an order has no id")
        if ident in seen:
            raise UpstreamBroken("order %s appears twice" % ident)
        seen.add(ident)
        created = order.get("create_time")
        if isinstance(created, bool) or not isinstance(created, int):
            raise UpstreamBroken("order %s has no integer create_time" % ident)
        placed = datetime.fromtimestamp(created, tz=timezone.utc)
        if not start <= placed < end:
            raise UpstreamBroken("order %s was created at %s, outside the window" % (ident, placed.isoformat()))
        status = order.get("status")
        if not isinstance(status, str) or not status:
            raise UpstreamBroken("order %s has no status" % ident)
        day = placed.date()
        payment = order.get("payment")
        if not isinstance(payment, dict):
            raise UpstreamBroken("order %s has no payment object" % ident)
        currency = payment.get("currency")
        if not isinstance(currency, str) or not _CURRENCY_RE.match(currency):
            raise UpstreamBroken("order %s has no payment currency" % ident)
        if status == "CANCELLED":
            tally.add(day, counted=False, cancelled=True)
            return
        if status == "UNPAID":
            tally.note_currency(currency)
            return
        items = order.get("line_items")
        if not isinstance(items, list):
            raise UpstreamBroken("order %s has no line_items" % ident)
        units = 0
        for item in items:
            if not isinstance(item, dict):
                raise UpstreamBroken("a line item of order %s is not an object" % ident)
            if item.get("display_status") != "CANCELLED":
                units += 1
        gross = minor_units(payment.get("total_amount"), currency, "total_amount of order %s" % ident)
        tally.add(day, counted=True, cancelled=False, units=units, gross=gross, currency=currency)

    async def fetch(self, *, window_start: date, window_end: date, cursor: str | None = None) -> AsyncIterator[FetchResult]:
        """The four daily figures for [window_start, window_end), written once the whole window is read.

        There is no resume cursor (a day needs every order of that day), so a cursor passed in is refused rather than ignored.
        """
        start, end = window_bounds(window_start, window_end)
        if cursor:
            raise ValueError("the TikTok Shop connector issues no cursor, so none can be resumed")
        body = {"create_time_ge": epoch(start), "create_time_lt": epoch(end)}
        tally = Tally(window_start, window_end, with_refunds=False)
        seen: set[str] = set()
        token = ""
        api_calls = throttle_waits = 0
        for _ in range(MAX_PAGES):
            query = {"page_size": str(PAGE_SIZE), "sort_field": "create_time", "sort_order": "ASC"}
            if token:
                query["page_token"] = token
            data, calls, waits = await self._call("POST", PATH_ORDERS, query, body)
            api_calls, throttle_waits = api_calls + calls, throttle_waits + waits
            payload = data.get("data")
            orders = payload.get("orders", []) if isinstance(payload, dict) else None
            if not isinstance(orders, list):
                raise UpstreamBroken("the orders/search answer has no data.orders list")
            for order in orders:
                self._add(order, start, end, seen, tally)
            token = payload.get("next_page_token") or ""
            if not isinstance(token, str):
                raise UpstreamBroken("next_page_token is not a string")
            if not token:
                break
        else:
            raise UpstreamBroken("more than %d pages in one window" % MAX_PAGES)
        if isinstance(payload.get("total_count"), int) and payload["total_count"] != len(seen):
            raise UpstreamBroken("total_count %s does not match the %d orders read" % (payload["total_count"], len(seen)))
        raw = {"source": "order/202309", "shop": urlsplit(self._base).netloc}
        yield FetchResult(points=tally.points(raw), cursor=None, api_calls=api_calls, throttle_waits=throttle_waits)
