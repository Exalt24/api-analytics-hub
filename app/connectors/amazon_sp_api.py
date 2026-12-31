"""Amazon Selling Partner API connector: orders per day, by the purchase date.

A connector behind the contract in `base.py` for a marketplace. It reads the Orders API (v0) `getOrders` operation and writes two daily
keys: `amazon_orders` (how many orders were placed that UTC day, cancelled ones left out) and `amazon_order_revenue` (the sum of their
`OrderTotal`, in the order's own currency). It has been run only against the stand-in server in `amazon_sp_api_fake.py`, never against a
live seller account: none is held. Every fact about the calls, with the page it came from and what is not confirmed, is in
docs/COMMERCE_ERP_SOURCES.md.

WHAT IT CALLS. `GET {endpoint}/orders/v0/orders` with `MarketplaceIds`, `CreatedAfter` and `CreatedBefore` (ISO 8601), `MaxResultsPerPage=100`
and, on later pages, `NextToken`. The answer is `{"payload": {"Orders": [...], "NextToken": "..."}}`; no `NextToken` means the last page.
`CreatedBefore` "must be equal to or after the `CreatedAfter` date and at least two minutes before current time", so a window that runs
up to now is asked for up to two and a half minutes ago. `CreatedAfter` and `CreatedBefore` are both inclusive ("after (or at)",
"before (or at)"), so an order placed at exactly a slice's end midnight belongs to the next one and is dropped from this one.

THE TOKEN. A Login with Amazon access token, asked for with the seller's refresh token (`grant_type=refresh_token`, `client_id`,
`client_secret`) at the LWA server, valid for an hour, kept in memory until a minute before it ends, and sent only in `x-amz-access-token`.
No AWS signature is built: the connect page lists the LWA token as what authorizes a call. The refresh token and client secret are held in
`Secret`s and no URL, query or response body is put in an error message.

THE LIMIT. getOrders has a usage plan of 0.0167 requests a second with a burst of 20, which is one request a minute once the burst is spent.
A 429 carries no documented `Retry-After`, so the wait is the header when it is there and 60 seconds otherwise; that is longer than the
retrier's cap and is handed back as `RateLimited` for the runner to own.

THE WINDOW IS READ A WEEK AT A TIME, NEWEST FIRST, THEN WRITTEN. A day's total needs every order placed that day and a day can span pages,
so a week counts only once all its pages are in; the points are yielded once. A day with no order in a week read is written as zeros. When the
rate limit ends the reading, the weeks read are written, the run is partial and says from which day; the clock asks for the days before on later turns. A week with more orders than the burst
allows (about 2,000) cannot be read: the run fails as rate limited.

MONEY. `OrderTotal.Amount` is a string, read as an exact decimal, with `OrderTotal.CurrencyCode`. A pending order has no `OrderTotal` yet: it
is counted as an order and adds nothing to revenue until a later sync restates the day. A window whose orders name two currencies is refused.
"""
from __future__ import annotations

import os
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, AsyncIterator, Callable, Mapping

import httpx

from app.crypto import Secret

from .base import AuthExpired, AuthRevoked, CanonicalPoint, Connector, FetchResult, RateLimited, UpstreamBroken
from .common import Retrier, Retry, minor_units, retry_after

LWA_URL = "https://api.amazon.com/auth/o2/token"
ENDPOINTS = {
    "na": "https://sellingpartnerapi-na.amazon.com",
    "eu": "https://sellingpartnerapi-eu.amazon.com",
    "fe": "https://sellingpartnerapi-fe.amazon.com",
}
SUPPORTED = frozenset({"amazon_orders", "amazon_order_revenue"})
#: "MaxResultsPerPage ... Value must be 1 - 100. Default 100."
PAGE_SIZE = 100
MAX_PAGES = 500
#: "CreatedBefore ... at least two minutes before current time."
MIN_AGE = timedelta(minutes=2)
#: Days asked for at a time, newest first, so a seller with more orders than the rate limit allows still gets the recent ones.
SLICE_DAYS = 7
#: getOrders usage plan: 0.0167 requests a second, so one request a minute once the burst of 20 is spent.
DEFAULT_429_WAIT = 60.0
TOKEN_SKEW = timedelta(seconds=60)
USER_AGENT = "api-analytics-hub/1.0 (Language=Python)"

_MARKETPLACE_RE = re.compile(r"^[A-Z0-9]{8,16}$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_purchase(text: Any, ident: str) -> datetime:
    if not isinstance(text, str) or not text:
        raise UpstreamBroken("order %s has no PurchaseDate" % ident)
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise UpstreamBroken("order %s has a PurchaseDate that is not ISO 8601" % ident) from None
    if moment.tzinfo is None:
        raise UpstreamBroken("order %s has a PurchaseDate with no time zone" % ident)
    return moment.astimezone(timezone.utc)


def _error_code(response: httpx.Response) -> str:
    """The first `errors[].code` of an SP-API error body, else an empty string. Only the code is ever read, never the message."""
    try:
        body = response.json()
    except ValueError:
        return ""
    errors = body.get("errors") if isinstance(body, dict) else None
    first = errors[0] if isinstance(errors, list) and errors and isinstance(errors[0], dict) else {}
    return str(first.get("code") or "")[:60]


def _midnight(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=timezone.utc)


class AmazonSpApiConnector(Connector):
    platform = "amazon_sp_api"
    supported_metrics = SUPPORTED
    #: Every day read gets a row of this, zero or not, so a day without one was never read and the clock asks for it again.
    fills_unread_days = "amazon_orders"

    def __init__(
        self,
        *,
        marketplace_ids: str | list[str],
        client_id: str,
        client_secret: str,
        refresh_token: str,
        region: str = "na",
        base_url: str | None = None,
        lwa_url: str = LWA_URL,
        client: httpx.AsyncClient | None = None,
        retrier: Retrier | None = None,
        clock: Callable[[], datetime] | None = None,
        **retry_options: Any,
    ):
        ids = [p.strip() for p in (marketplace_ids.split(",") if isinstance(marketplace_ids, str) else marketplace_ids) if p and p.strip()]
        if not ids or len(ids) > 50 or any(not _MARKETPLACE_RE.match(i) for i in ids):
            raise ValueError("marketplace_ids must be one to fifty marketplace ids such as ATVPDKIKX0DER")
        if region not in ENDPOINTS and base_url is None:
            raise ValueError("region must be one of %s" % ", ".join(sorted(ENDPOINTS)))
        for name, value in (("client_id", client_id), ("client_secret", client_secret), ("refresh_token", refresh_token)):
            if not isinstance(value, str) or not value.strip():
                raise ValueError("%s is required" % name)
        self.marketplace_ids = ids
        self.client_id = client_id.strip()
        self._client_secret = Secret(client_secret.strip())
        self._refresh_token = Secret(refresh_token.strip())
        self._base = (base_url or ENDPOINTS[region]).rstrip("/")
        self._lwa_url = lwa_url
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=30.0)
        self._retrier = retrier or Retrier(**retry_options)
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._token: Secret | None = None
        self._token_until: datetime | None = None
        #: The `x-amzn-RateLimit-Limit` header of the last orders answer, for the runner to read. None until one carried it.
        self.rate_limit: str | None = None
        self.degraded_metrics: set[str] = set()

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, **kwargs: Any) -> "AmazonSpApiConnector":
        """Build from AMAZON_SP_MARKETPLACE_IDS, AMAZON_SP_CLIENT_ID, AMAZON_SP_CLIENT_SECRET and AMAZON_SP_REFRESH_TOKEN."""
        env = os.environ if env is None else env
        names = ("AMAZON_SP_MARKETPLACE_IDS", "AMAZON_SP_CLIENT_ID", "AMAZON_SP_CLIENT_SECRET", "AMAZON_SP_REFRESH_TOKEN")
        missing = [n for n in names if not env.get(n)]
        if missing:
            raise ValueError("set %s in the environment" % " and ".join(missing))
        for var, key in (("AMAZON_SP_REGION", "region"), ("AMAZON_SP_API_BASE_URL", "base_url"), ("AMAZON_SP_LWA_URL", "lwa_url")):
            if env.get(var):
                kwargs.setdefault(key, env[var])
        return cls(marketplace_ids=env[names[0]], client_id=env[names[1]], client_secret=env[names[2]], refresh_token=env[names[3]], **kwargs)

    def __repr__(self) -> str:
        return "AmazonSpApiConnector(marketplace_ids=%r, base_url=%r)" % (self.marketplace_ids, self._base)

    @property
    def external_account(self) -> str:
        return ",".join(self.marketplace_ids)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    # ------------------------------------------------------------------ the token

    def _classify_lwa(self, response: httpx.Response) -> Retry | None:
        http = response.status_code
        if http == 200:
            return None
        if http in (400, 401, 403):
            # LWA answers `invalid_grant` for a refresh token the seller revoked and `invalid_client` for a wrong client id or secret.
            raise AuthRevoked("Login with Amazon refused the credentials (HTTP %d)" % http)
        if http == 429 or http >= 500:
            wait = retry_after(response)
            return Retry(wait, "LWA HTTP %d" % http)
        raise UpstreamBroken("Login with Amazon answered HTTP %d" % http)

    async def _bearer(self) -> str:
        now = self._clock()
        if self._token is not None and self._token_until is not None and now < self._token_until - TOKEN_SKEW:
            return self._token.reveal()

        async def send() -> httpx.Response:
            return await self._client.post(
                self._lwa_url,
                data={"grant_type": "refresh_token", "refresh_token": self._refresh_token.reveal(),
                      "client_id": self.client_id, "client_secret": self._client_secret.reveal()},
                headers={"Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"})

        response, _, _ = await self._retrier.run(send, self._classify_lwa)
        try:
            body = response.json()
        except ValueError:
            raise UpstreamBroken("Login with Amazon answered 200 with a body that is not JSON") from None
        token, kind, expires = (body.get("access_token"), body.get("token_type"), body.get("expires_in")) if isinstance(body, dict) else (None, None, None)
        if not isinstance(token, str) or not token or len(token.encode()) > 2048:
            raise UpstreamBroken("Login with Amazon returned no usable access_token")
        if not isinstance(kind, str) or kind.lower() != "bearer":
            raise UpstreamBroken("Login with Amazon returned a token of type %r, not bearer" % (kind,))
        if isinstance(expires, bool) or not isinstance(expires, int) or expires <= 0:
            raise UpstreamBroken("Login with Amazon returned no expires_in")
        self._token, self._token_until = Secret(token), now + timedelta(seconds=expires)
        return token

    # ------------------------------------------------------------------ transport

    def _classify(self, response: httpx.Response) -> Retry | None:
        http = response.status_code
        if http == 200:
            return None
        code = _error_code(response)
        if http == 401:
            self._token = None
            raise AuthExpired("the access token was rejected (HTTP 401)")
        if http == 403:
            # The 403 page lists "Access Denied, Unauthorized, Expired Token, or Invalid Signature" under one status. An expired token is
            # told apart by its code; the codes are UNVERIFIED (docs/COMMERCE_ERP_SOURCES.md), so any other 403 is read as no access.
            if "expired" in code.lower() or code in ("InvalidToken", "Unauthorized"):
                self._token = None
                raise AuthExpired("the access token was refused (%s)" % (code or "HTTP 403"))
            raise AuthRevoked("no access to the Orders API for this seller (%s)" % (code or "HTTP 403"))
        if http == 429 or http >= 500:
            wait = retry_after(response)
            return Retry(wait if wait is not None else (DEFAULT_429_WAIT if http == 429 else None), "HTTP %d" % http)
        raise UpstreamBroken("Amazon refused the request (HTTP %d %s)" % (http, code))

    async def _get_orders(self, params: Mapping[str, str]) -> tuple[dict, int, int]:
        async def send() -> httpx.Response:
            headers = {"x-amz-access-token": await self._bearer(), "x-amz-date": self._clock().strftime("%Y%m%dT%H%M%SZ"),
                       "user-agent": USER_AGENT, "accept": "application/json"}
            return await self._client.get(self._base + "/orders/v0/orders", params=dict(params), headers=headers)

        response, calls, waits = await self._retrier.run(send, self._classify)
        self.rate_limit = response.headers.get("x-amzn-RateLimit-Limit") or self.rate_limit
        try:
            body = response.json()
        except ValueError:
            raise UpstreamBroken("Amazon answered 200 with a body that is not JSON") from None
        payload = body.get("payload") if isinstance(body, dict) else None
        if not isinstance(payload, dict) or not isinstance(payload.get("Orders"), list):
            raise UpstreamBroken("the getOrders answer has no payload.Orders list")
        return payload, calls, waits

    # ------------------------------------------------------------------ public

    async def verify(self) -> str:
        """One order page of the last hour, the cheapest authenticated call that touches the Orders API."""
        end = self._clock() - MIN_AGE - timedelta(seconds=30)
        params = {"MarketplaceIds": ",".join(self.marketplace_ids), "CreatedAfter": _iso(end - timedelta(hours=1)),
                  "CreatedBefore": _iso(end), "MaxResultsPerPage": "1"}
        await self._get_orders(params)
        return "Amazon Selling Partner API, marketplaces %s" % ",".join(self.marketplace_ids)

    def _add(self, orders: list, start: datetime, end: datetime, ids: set[str], totals: dict[date, list[int]], currencies: set[str]) -> None:
        for order in orders:
            if not isinstance(order, dict):
                raise UpstreamBroken("an order is %s, not an object" % type(order).__name__)
            ident = order.get("AmazonOrderId")
            if not isinstance(ident, str) or not ident:
                raise UpstreamBroken("an order has no AmazonOrderId")
            placed = _parse_purchase(order.get("PurchaseDate"), ident)
            if placed == end:
                continue                                         # CreatedBefore is inclusive: this one is the next slice's
            if ident in ids:
                raise UpstreamBroken("order %s appears twice" % ident)
            ids.add(ident)
            if not start <= placed < end:
                raise UpstreamBroken("order %s was placed at %s, outside the window" % (ident, _iso(placed)))
            status = order.get("OrderStatus")
            if not isinstance(status, str) or not status:
                raise UpstreamBroken("order %s has no OrderStatus" % ident)
            total = order.get("OrderTotal")
            amount = 0
            if total is not None:
                if not isinstance(total, dict):
                    raise UpstreamBroken("OrderTotal of order %s is not an object" % ident)
                currency = total.get("CurrencyCode")
                if not isinstance(currency, str) or not _CURRENCY_RE.match(currency):
                    raise UpstreamBroken("OrderTotal of order %s has no CurrencyCode" % ident)
                currencies.add(currency)
                if len(currencies) > 1:
                    raise UpstreamBroken("orders name two currencies: %s" % ", ".join(sorted(currencies)))
                amount = minor_units(total.get("Amount"), currency, "OrderTotal of order %s" % ident)
            if status == "Canceled":
                continue                                         # an order that was never fulfilled is not revenue or a sale
            row = totals.setdefault(placed.date(), [0, 0])
            row[0] += 1
            row[1] += amount

    async def fetch(self, *, window_start: date, window_end: date, cursor: str | None = None) -> AsyncIterator[FetchResult]:
        """Two canonical rows per day for [window_start, window_end), written once the reading is over.

        The window is asked for a week at a time, newest first. When the rate limit ends the reading early, the days read in full are written
        and the run is partial. Today is read as far as two minutes ago, the latest `getOrders` accepts.

        There is no resume cursor (see the module note), so a cursor passed in is refused rather than ignored.
        """
        if window_end <= window_start:
            raise ValueError("the window must hold at least one day")
        if cursor:
            raise ValueError("the Amazon connector issues no cursor, so none can be resumed")
        cutoff = self._clock() - MIN_AGE - timedelta(seconds=30)
        if _midnight(window_start) >= cutoff:
            raise ValueError("the window starts less than two minutes ago or later, so there is nothing to ask Amazon for yet")
        self.degraded_metrics: set[str] = set()
        self.partial_reason: str | None = None
        #: The first day this reading holds; the run's window is recorded from here when the reading ends early.
        self.read_from: date | None = None
        ids: set[str] = set()
        totals: dict[date, list[int]] = {}
        currencies: set[str] = set()
        calls = waits = 0
        read_from, last = window_end, window_end
        while last > window_start:
            first = max(window_start, last - timedelta(days=SLICE_DAYS))
            start, end = _midnight(first), min(_midnight(last), cutoff)
            params: dict[str, str] = {"MarketplaceIds": ",".join(self.marketplace_ids), "CreatedAfter": _iso(start),
                                      "CreatedBefore": _iso(end), "MaxResultsPerPage": str(PAGE_SIZE)}
            try:
                for _ in range(MAX_PAGES if start < end else 0):
                    payload, c, w = await self._get_orders(params)
                    calls, waits = calls + c, waits + w
                    self._add(payload["Orders"], start, end, ids, totals, currencies)
                    token = payload.get("NextToken")
                    if not token:
                        break
                    if not isinstance(token, str):
                        raise UpstreamBroken("NextToken is not a string")
                    params = {**params, "NextToken": token}
                else:
                    if start < end:
                        raise UpstreamBroken("more than %d pages in one window" % MAX_PAGES)
            except RateLimited as exc:
                if read_from == window_end:
                    raise
                self.degraded_metrics = set(SUPPORTED)
                why = ("Amazon limits how fast orders can be asked for" if "HTTP 429" in str(exc) else "Amazon could not be reached for the rest")
                self.partial_reason = ("Only the days from %d %s were read, since %s. The days before are asked for again on a later turn."
                                       % (read_from.day, read_from.strftime("%B %Y"), why))
                self.read_from = read_from
                break
            read_from = last = first
        currency = next(iter(currencies), None)
        raw = {"source": "orders/v0", "marketplaces": ",".join(self.marketplace_ids)}
        points: list[CanonicalPoint] = []
        day = read_from
        while day < window_end:
            n, revenue = totals.get(day, [0, 0])
            points.append(CanonicalPoint("amazon_orders", day, n, None, raw))
            if currency is not None:
                # With no priced order in the window there is no currency to put beside a zero, and money without one is refused.
                points.append(CanonicalPoint("amazon_order_revenue", day, revenue, currency, raw))
            day += timedelta(days=1)
        yield FetchResult(points=points, cursor=None, api_calls=calls, throttle_waits=waits)
