"""Shopee Open Platform v2 connector: orders per day, by the creation time.

A connector behind the contract in `base.py` for a marketplace. It reads `get_order_list` (cursor paging inside a 15 day range) and
`get_order_detail` (up to 50 order numbers) and writes the six daily figures described in marketplace_common.py. It has only run against the
stand-in server in `shopee_fake.py`: no Shopee seller account or partner app is held. Every fact about the calls, with the saved page it came
from and what is not confirmed, is in docs/MARKETPLACE_SOURCES.md.

THE SIGNATURE. Every call carries `partner_id`, `timestamp` and `sign` in the query. `sign` is the lowercase hex HMAC-SHA256, keyed with the
partner key, of the base string `partner_id + api path + timestamp` for a public API (the token refresh) and
`partner_id + api path + timestamp + access_token + shop_id` for a shop API, concatenated with no separator. The timestamp "is only valid for 5
minutes" and the shop calls also carry `access_token` and `shop_id` in the query.

THE TOKENS. The access token lives 4 hours. The refresh token lives 30 days and "can be used once only": the refresh call returns a new one, which
the caller must keep. This connector keeps both in memory, refreshes once when Shopee refuses the access token, retries the call a single time,
and hands every new pair to `on_tokens` so the runner can store it. A refresh Shopee refuses is `AuthRevoked`.

THE WINDOW. `get_order_list` allows at most 15 days between `time_from` and `time_to`, so the window is cut into pieces of 15 days. The page does
not say whether `time_to` is inclusive, so a piece ends one second early and an order is kept only if its own `create_time` falls in the window.
The list gives order numbers only; `get_order_detail` with `response_optional_fields=item_list,total_amount,pay_time` gives the status, currency,
amount and items. The whole window is read, then the points are written once.

STATUS AND MONEY. UNPAID orders are left out and CANCELLED orders are counted apart. `total_amount` is "the total amount paid by the buyer", a
JSON number read as an exact decimal, and exists only once the buyer has paid. A returned item (`returned_qty`) is refunded at its
`model_discounted_price`; a bundle deal item has price 0 on this page, so its refund is 0 (docs/MARKETPLACE_SOURCES.md).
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

import httpx

from app.crypto import Secret

from .base import AuthExpired, AuthRevoked, CanonicalPoint, Connector, FetchResult, ProtectedDataDenied, UpstreamBroken
from .common import Retrier, Retry, minor_units, retry_after, to_decimal, whole_number
from .marketplace_common import Tally, chunks, epoch, window_bounds

PRODUCTION_HOST = "https://partner.shopeemobile.com"
SUPPORTED = frozenset({"orders", "cancelled_orders", "units_sold", "gross_sales", "refunds", "net_sales"})
#: "The maximum date range that may be specified with the time_from and time_to fields is 15 days."
MAX_RANGE_DAYS = 15
#: "The limit of page_size if between 1 and 100."
LIST_PAGE_SIZE = 100
#: get_order_detail: "limit [1,50]".
DETAIL_BATCH = 50
MAX_PAGES = 1000
#: "the timestamp ... is only valid for 5 minutes", so a token is renewed with a margin well inside the 4 hours.
TOKEN_SKEW_SECONDS = 120
DETAIL_FIELDS = "item_list,total_amount,pay_time"

PATH_ORDER_LIST = "/api/v2/order/get_order_list"
PATH_ORDER_DETAIL = "/api/v2/order/get_order_detail"
PATH_SHOP_INFO = "/api/v2/shop/get_shop_info"
PATH_REFRESH = "/api/v2/auth/access_token/get"

_ID_RE = re.compile(r"^[0-9]{1,18}$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")


def sign(partner_key: str, partner_id: str, path: str, timestamp: int, access_token: str | None = None, shop_id: str | None = None) -> str:
    """The documented signature: HMAC-SHA256 over the concatenated base string, hex, lowercase, keyed with the partner key."""
    base = "%s%s%d" % (partner_id, path, timestamp)
    if access_token is not None:
        base += "%s%s" % (access_token, shop_id)
    return hmac.new(partner_key.encode(), base.encode(), hashlib.sha256).hexdigest()


def _body(response: httpx.Response) -> dict:
    try:
        body = json.loads(response.text, parse_float=Decimal)
    except ValueError:
        raise UpstreamBroken("Shopee answered with a body that is not JSON (HTTP %d)" % response.status_code) from None
    if not isinstance(body, dict):
        raise UpstreamBroken("Shopee answered with %s, not an object" % type(body).__name__)
    return body


class ShopeeConnector(Connector):
    platform = "shopee"
    supported_metrics = SUPPORTED

    def __init__(
        self,
        *,
        partner_id: str | int,
        partner_key: str,
        shop_id: str | int,
        access_token: str,
        refresh_token: str,
        access_token_expires_at: int | None = None,
        base_url: str | None = None,
        client: httpx.AsyncClient | None = None,
        retrier: Retrier | None = None,
        clock: Callable[[], datetime] | None = None,
        on_tokens: Callable[[dict], None] | None = None,
        **retry_options: Any,
    ):
        if not _ID_RE.match(str(partner_id).strip()):
            raise ValueError("partner_id must be the number from the Open Platform console")
        if not _ID_RE.match(str(shop_id).strip()):
            raise ValueError("shop_id must be the number of the authorised shop")
        for name, value in (("partner_key", partner_key), ("access_token", access_token), ("refresh_token", refresh_token)):
            if not isinstance(value, str) or not value.strip():
                raise ValueError("%s is required" % name)
        self.partner_id = str(partner_id).strip()
        self.shop_id = str(shop_id).strip()
        self._partner_key = Secret(partner_key.strip())
        self._access = Secret(access_token.strip())
        self._refresh = Secret(refresh_token.strip())
        self._expires_at = access_token_expires_at
        self._base = (base_url or PRODUCTION_HOST).rstrip("/")
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=30.0)
        self._retrier = retrier or Retrier(**retry_options)
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._on_tokens = on_tokens
        self._lock = asyncio.Lock()
        #: How many times the token pair was renewed, for a test or the runner to read.
        self.refresh_count = 0
        self.degraded_metrics: set[str] = set()

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, **kwargs: Any) -> "ShopeeConnector":
        """Build from SHOPEE_PARTNER_ID, SHOPEE_PARTNER_KEY, SHOPEE_SHOP_ID, SHOPEE_ACCESS_TOKEN and SHOPEE_REFRESH_TOKEN."""
        env = os.environ if env is None else env
        names = ("SHOPEE_PARTNER_ID", "SHOPEE_PARTNER_KEY", "SHOPEE_SHOP_ID", "SHOPEE_ACCESS_TOKEN", "SHOPEE_REFRESH_TOKEN")
        missing = [n for n in names if not env.get(n)]
        if missing:
            raise ValueError("set %s in the environment" % " and ".join(missing))
        if env.get("SHOPEE_API_BASE_URL"):
            kwargs.setdefault("base_url", env["SHOPEE_API_BASE_URL"])
        return cls(partner_id=env[names[0]], partner_key=env[names[1]], shop_id=env[names[2]], access_token=env[names[3]], refresh_token=env[names[4]], **kwargs)

    def __repr__(self) -> str:
        return "ShopeeConnector(partner_id=%r, shop_id=%r, base_url=%r)" % (self.partner_id, self.shop_id, self._base)

    @property
    def external_account(self) -> str:
        return self.shop_id

    @property
    def refresh_token_in_use(self) -> str:
        """The newest refresh token, which a caller must store: Shopee's old one is spent by a refresh."""
        return self._refresh.reveal()

    def rotated_credentials(self) -> dict[str, str]:
        return {"access_token": self._access.reveal(), "refresh_token": self._refresh.reveal()}

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    # ------------------------------------------------------------------ classification

    def _classify(self, response: httpx.Response) -> Retry | None:
        """None keeps the answer. A Retry is a failure that may pass. A typed error is one retrying cannot fix."""
        http = response.status_code
        if http == 429:
            return Retry(retry_after(response), "HTTP 429")
        if http >= 500:
            return Retry(retry_after(response), "HTTP %d" % http)
        try:
            body = json.loads(response.text)
        except ValueError:
            body = None
        error = str(body.get("error") or "") if isinstance(body, dict) else ""
        if not error:
            if http == 200:
                return None
            raise UpstreamBroken("Shopee refused the request (HTTP %d)" % http)
        message = str(body.get("message") or "").lower() if isinstance(body, dict) else ""
        name = error.split(".")[-1]
        if name == "error_auth":
            # `Invalid access_token.` is the page's own example of this error. The refresh token's own refusal and any other error_auth
            # (a wrong partner key makes every signature wrong) need a person, so only the access token is renewed by a refresh.
            if "access_token" in message and "refresh" not in message:
                raise AuthExpired("Shopee refused the access token")
            raise AuthRevoked("Shopee refused the credentials (%s)" % error)
        if name == "error_permission":
            raise AuthRevoked("this app has no permission for the call (%s)" % error)
        if name in ("error_server", "error_network"):
            return Retry(retry_after(response), error)
        raise UpstreamBroken("Shopee refused the request (%s)" % error)

    # ------------------------------------------------------------------ tokens

    def _now(self) -> int:
        return epoch(self._clock())

    async def _renew(self, stale: str) -> None:
        """Refresh behind one lock. A caller that waited finds the token already renewed and does nothing."""
        async with self._lock:
            if self._access.reveal() != stale:
                return
            body = {"refresh_token": self._refresh.reveal(), "partner_id": int(self.partner_id), "shop_id": int(self.shop_id)}
            payload = json.dumps(body, separators=(",", ":"))

            async def send() -> httpx.Response:
                stamp = self._now()
                query = {"partner_id": self.partner_id, "timestamp": str(stamp),
                         "sign": sign(self._partner_key.reveal(), self.partner_id, PATH_REFRESH, stamp)}
                return await self._client.post(self._base + PATH_REFRESH, params=query, content=payload, headers={"Content-Type": "application/json"})

            response, _, _ = await self._retrier.run(send, self._classify_refresh)
            data = _body(response)
            access, new_refresh, lifetime = data.get("access_token"), data.get("refresh_token"), data.get("expire_in")
            if not isinstance(access, str) or not access or not isinstance(new_refresh, str) or not new_refresh:
                raise UpstreamBroken("the Shopee token refresh returned no token pair")
            if isinstance(lifetime, bool) or not isinstance(lifetime, int) or lifetime <= 0:
                raise UpstreamBroken("the Shopee token refresh returned no expire_in")
            self._access, self._refresh = Secret(access), Secret(new_refresh)
            self._expires_at = self._now() + lifetime
            self.refresh_count += 1
            if self._on_tokens is not None:
                self._on_tokens({"access_token": access, "refresh_token": new_refresh, "access_token_expires_at": self._expires_at})
            await self.keep_now()

    def _classify_refresh(self, response: httpx.Response) -> Retry | None:
        try:
            return self._classify(response)
        except AuthExpired:
            raise AuthRevoked("Shopee refused the refresh token") from None

    # ------------------------------------------------------------------ transport

    async def _shop_get(self, path: str, params: Mapping[str, str]) -> tuple[dict, int, int]:
        """One signed shop call. A refused access token is renewed once and the call repeated once."""
        if self._expires_at is not None and self._now() >= self._expires_at - TOKEN_SKEW_SECONDS:
            await self._renew(self._access.reveal())
        for attempt in range(2):
            stale = self._access.reveal()
            try:
                return await self._shop_get_once(path, params)
            except AuthExpired:
                if attempt == 1:
                    raise
                await self._renew(stale)
        raise AssertionError("unreachable")  # pragma: no cover

    async def _shop_get_once(self, path: str, params: Mapping[str, str]) -> tuple[dict, int, int]:
        async def send() -> httpx.Response:
            stamp = self._now()
            token = self._access.reveal()
            query = {**params, "partner_id": self.partner_id, "timestamp": str(stamp), "access_token": token, "shop_id": self.shop_id,
                     "sign": sign(self._partner_key.reveal(), self.partner_id, path, stamp, token, self.shop_id)}
            return await self._client.get(self._base + path, params=query, headers={"accept": "application/json"})

        response, calls, waits = await self._retrier.run(send, self._classify)
        return _body(response), calls, waits

    # ------------------------------------------------------------------ public

    async def verify(self) -> str:
        """get_shop_info: the cheapest signed call, and it says whether the shop is in good standing."""
        data, _, _ = await self._shop_get(PATH_SHOP_INFO, {})
        status = data.get("status")
        if status in ("BANNED", "FROZEN"):
            raise ProtectedDataDenied("the Shopee shop is %s" % status)
        return "Shopee shop %s (%s)" % (data.get("shop_name") or self.shop_id, data.get("region") or "region unknown")

    async def _order_numbers(self, start: datetime, end: datetime, tally_calls: list[int]) -> list[str]:
        """Every order number created in [start, end), paged by cursor inside 15 day pieces."""
        numbers: list[str] = []
        seen: set[str] = set()
        for lo, hi in chunks(start, end, MAX_RANGE_DAYS):
            cursor = ""
            for _ in range(MAX_PAGES):
                params = {"time_range_field": "create_time", "time_from": str(epoch(lo)), "time_to": str(epoch(hi) - 1), "page_size": str(LIST_PAGE_SIZE)}
                if cursor:
                    params["cursor"] = cursor
                data, calls, waits = await self._shop_get(PATH_ORDER_LIST, params)
                tally_calls[0] += calls
                tally_calls[1] += waits
                response = data.get("response")
                orders = response.get("order_list") if isinstance(response, dict) else None
                if not isinstance(orders, list):
                    raise UpstreamBroken("the get_order_list answer has no response.order_list")
                for item in orders:
                    sn = item.get("order_sn") if isinstance(item, dict) else None
                    if not isinstance(sn, str) or not sn:
                        raise UpstreamBroken("an order in the list has no order_sn")
                    if sn in seen:
                        raise UpstreamBroken("order %s appears twice" % sn)
                    seen.add(sn)
                    numbers.append(sn)
                if not response.get("more"):
                    break
                cursor = response.get("next_cursor")
                if not isinstance(cursor, str) or not cursor:
                    raise UpstreamBroken("more is true but next_cursor is empty")
            else:
                raise UpstreamBroken("more than %d pages in one range" % MAX_PAGES)
        return numbers

    def _add(self, order: Any, start: datetime, end: datetime, tally: Tally) -> None:
        if not isinstance(order, dict):
            raise UpstreamBroken("an order is %s, not an object" % type(order).__name__)
        sn = order.get("order_sn")
        if not isinstance(sn, str) or not sn:
            raise UpstreamBroken("an order has no order_sn")
        created = order.get("create_time")
        if isinstance(created, bool) or not isinstance(created, int):
            raise UpstreamBroken("order %s has no integer create_time" % sn)
        placed = datetime.fromtimestamp(created, tz=timezone.utc)
        if not start <= placed < end:
            raise UpstreamBroken("order %s was created at %s, outside the window" % (sn, placed.isoformat()))
        status = order.get("order_status")
        if not isinstance(status, str) or not status:
            raise UpstreamBroken("order %s has no order_status" % sn)
        currency = order.get("currency")
        if not isinstance(currency, str) or not _CURRENCY_RE.match(currency):
            raise UpstreamBroken("order %s has no currency" % sn)
        day = placed.date()
        if status == "CANCELLED":
            tally.add(day, counted=False, cancelled=True)
            return
        if status == "UNPAID":
            tally.note_currency(currency)
            return
        items = order.get("item_list")
        if not isinstance(items, list):
            raise UpstreamBroken("order %s has no item_list" % sn)
        units, refund_value = 0, Decimal(0)
        for item in items:
            if not isinstance(item, dict):
                raise UpstreamBroken("an item of order %s is not an object" % sn)
            units += whole_number(item.get("model_quantity_purchased"), "model_quantity_purchased of order %s" % sn)
            returned = whole_number(item.get("returned_qty", 0), "returned_qty of order %s" % sn)
            if returned:
                refund_value += to_decimal(item.get("model_discounted_price"), "model_discounted_price of order %s" % sn) * returned
        total = order.get("total_amount")
        gross = minor_units(total, currency, "total_amount of order %s" % sn) if total is not None else 0
        refund = minor_units(refund_value, currency, "returned value of order %s" % sn)
        tally.add(day, counted=True, cancelled=False, units=units, gross=gross, refunds=refund, currency=currency)

    async def fetch(self, *, window_start: date, window_end: date, cursor: str | None = None) -> AsyncIterator[FetchResult]:
        """The six daily figures for [window_start, window_end), written once the whole window is read.

        There is no resume cursor (a day needs every order of that day), so a cursor passed in is refused rather than ignored.
        """
        start, end = window_bounds(window_start, window_end)
        if cursor:
            raise ValueError("the Shopee connector issues no cursor, so none can be resumed")
        counters = [0, 0]
        numbers = await self._order_numbers(start, end, counters)
        tally = Tally(window_start, window_end, with_refunds=True)
        for i in range(0, len(numbers), DETAIL_BATCH):
            batch = numbers[i:i + DETAIL_BATCH]
            data, calls, waits = await self._shop_get(PATH_ORDER_DETAIL, {"order_sn_list": ",".join(batch), "response_optional_fields": DETAIL_FIELDS})
            counters[0] += calls
            counters[1] += waits
            response = data.get("response")
            orders = response.get("order_list") if isinstance(response, dict) else None
            if not isinstance(orders, list):
                raise UpstreamBroken("the get_order_detail answer has no response.order_list")
            got = {o.get("order_sn") for o in orders if isinstance(o, dict)}
            if got != set(batch) or len(orders) != len(batch):
                raise UpstreamBroken("get_order_detail did not return exactly the %d orders asked for" % len(batch))
            for order in orders:
                self._add(order, start, end, tally)
        raw = {"source": "v2.order", "shop_id": self.shop_id}
        yield FetchResult(points=tally.points(raw), cursor=None, api_calls=counters[0], throttle_waits=counters[1])
