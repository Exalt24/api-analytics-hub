"""Shopify Admin GraphQL connector.

WHY THE PACING LOGIC LOOKS LIKE THIS, because it is the whole point of the file.

Shopify's Admin GraphQL API is rate limited by CALCULATED QUERY COST against a
leaky bucket, not by requests per second. On a standard plan the bucket holds
1000 points and refills at 50 points per second, and a single query may not cost
more than 1000 points regardless of plan. Crucially, EVERY response carries
`extensions.cost.throttleStatus` with `maximumAvailable`, `currentlyAvailable`
and `restoreRate`.

So the correct pace is READ FROM THE RESPONSE, never assumed. I learned that the
expensive way on a different platform: I measured its documented limit once, got
a number twelve times higher than the docs, built for it, and watched the same
header read the documented value later the same day. Both readings were correct;
the limit varied by load, exactly as its docs said. A single reading of a varying
value is not a measurement.

Two Shopify specifics worth encoding rather than discovering in production:

  * The bucket is checked against the REQUESTED cost before execution, then
    refunded the difference between requested and actual afterwards. So a query
    that fetches fewer nodes than it asked for costs less than it reserved, and
    pacing on requested cost alone over-throttles.
  * `currentlyAvailable` can drop without you spending it, because the bucket is
    per app per shop and another process may share it. Treating it as
    authoritative rather than tracking spend locally is the only safe read.
"""
from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, AsyncIterator, Awaitable, Callable, Mapping

import httpx

from .base import (
    AuthExpired,
    AuthRevoked,
    ProtectedDataDenied,
    CanonicalPoint,
    Connector,
    FetchResult,
    RateLimited,
    UpstreamBroken,
)

# Pinned deliberately. An unpinned "latest" means Shopify can change a field's
# shape under a running sync, and the failure looks like bad data rather than a
# version bump.
API_VERSION = "2026-07"

# Keep a third of the bucket in reserve. Not superstition: the bucket is shared
# per app per shop, so another process can spend concurrently, and a query is
# rejected on REQUESTED cost before execution. Running the bucket to zero means
# the next legitimate query is refused rather than merely slowed.
BUCKET_RESERVE_RATIO = 0.33

ORDERS_QUERY = """
query Orders($first: Int!, $after: String, $q: String!) {
  orders(first: $first, after: $after, query: $q, sortKey: CREATED_AT) {
    pageInfo { hasNextPage endCursor }
    nodes {
      id
      createdAt
      processedAt
      cancelledAt
      test
      currentTotalPriceSet { shopMoney { amount currencyCode } }
      totalPriceSet { shopMoney { amount currencyCode } }
      totalRefundedSet { shopMoney { amount currencyCode } }
      customer { id }
    }
  }
}
"""

#: The same query with the protected field removed. Kept as a separate literal
#: rather than assembled from fragments because a query string that is built at
#: runtime is a query nobody has ever read in full.
ORDERS_QUERY_NO_CUSTOMER = """
query Orders($first: Int!, $after: String, $q: String!) {
  orders(first: $first, after: $after, query: $q, sortKey: CREATED_AT) {
    pageInfo { hasNextPage endCursor }
    nodes {
      id
      createdAt
      processedAt
      cancelledAt
      test
      currentTotalPriceSet { shopMoney { amount currencyCode } }
      totalPriceSet { shopMoney { amount currencyCode } }
      totalRefundedSet { shopMoney { amount currencyCode } }
    }
  }
}
"""

SHOP_QUERY = "query { shop { name myshopifyDomain currencyCode } }"

#: Which days hold an order the store has changed: a refund, an edit or a cancellation that arrives after its day has left the scheduled window.
CHANGED_QUERY = """
query ChangedOrders($first: Int!, $after: String, $q: String!) {
  orders(first: $first, after: $after, query: $q, sortKey: UPDATED_AT) {
    pageInfo { hasNextPage endCursor }
    nodes {
      id
      createdAt
      processedAt
    }
  }
}
"""

#: Asked from a little before the last read, so a change stamped while that read was running is not missed.
CHANGED_SLACK = timedelta(minutes=10)
#: Past this many changed days one long read costs less than a read for each.
MANY_CHANGED_DAYS = 10
#: A shop that is busy or out of reach is asked this many times, and a wait longer than LONGEST_WAIT seconds is left to the next run.
ATTEMPTS = 4
LONGEST_WAIT = 30.0
#: How far back from the window's end a changed day is still read: the days a store serves whole without the approval for older orders. A day
#: past that would be written from the part of it still served.
CHANGED_REACH = timedelta(days=60)


def _order_day(node: Mapping[str, Any]) -> date:
    """The UTC day an order counts on. processedAt is what the platform attributes the sale to, and is the only one of the two that an import or
    a backfill can set; createdAt is the fallback, and missing both is a hard error rather than an implicit today. Shopify sends ISO-8601 with an
    offset, so it is turned to UTC before the date is taken: a shop in +13 would otherwise book a third of its day on the wrong one."""
    stamp = node.get("processedAt") or node.get("createdAt")
    if not stamp:
        raise UpstreamBroken("order with neither processedAt nor createdAt")
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone(timezone.utc).date()


def _money_to_minor(amount: str | float | int, currency: str) -> int:
    """Shopify returns money as a decimal STRING. Parse it as Decimal and scale.

    float(amount) is the bug this avoids: "19.99" becomes 19.989999999999998 and
    a day's worth of orders drifts by cents. Decimal keeps it exact, and the
    result is an integer in minor units from here on.
    """
    # Zero-decimal currencies exist (JPY, KRW) and scaling them by 100 invents
    # money that is not there.
    exponent = 0 if currency.upper() in _ZERO_DECIMAL else 2
    return int((Decimal(str(amount)) * (10**exponent)).to_integral_value())


_ZERO_DECIMAL = frozenset(
    {"JPY", "KRW", "VND", "CLP", "ISK", "XAF", "XOF", "BIF", "DJF", "GNF", "KMF",
     "MGA", "PYG", "RWF", "UGX", "VUV", "XPF"}
)


class ShopifyConnector(Connector):
    platform = "shopify"
    supported_metrics = frozenset(
        {"orders", "gross_sales", "refunds", "net_sales", "avg_order_value", "customers"}
    )

    def __init__(
        self,
        *,
        shop_domain: str,
        access_token: str | None = None,
        token_provider: Callable[[], str] | None = None,
        client: httpx.AsyncClient | None = None,
        page_size: int = 100,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ):
        if (access_token is None) == (token_provider is None):
            raise ValueError("give exactly one of access_token and token_provider")
        self._sleep = sleep
        # myshopify.com domain, not the storefront domain. Getting this wrong
        # yields a 404 that reads like a malformed query.
        self.shop_domain = shop_domain.replace("https://", "").strip("/")
        self._token = access_token
        #: Gives the token of a connection that renews itself (app/connectors/shopify_access.py).
        self._token_provider = token_provider
        self._page_size = page_size
        self._client = client or httpx.AsyncClient(timeout=30.0)
        #: Last throttle status Shopify reported. None until the first response,
        #: which is why the first call is allowed through unpaced.
        self._throttle: dict[str, float] | None = None
        #: Latched off the first time Shopify refuses the protected customer
        #: field, so the retry happens once rather than on every page.
        self._customer_field_allowed = True
        #: Metrics this connector had to stop reporting mid-run. A caller writing
        #: snapshots must know the difference between "zero" and "not available".
        self.degraded_metrics: set[str] = set()
        #: When the scheduled clock last read this shop. Set by the clock alone: a read by hand reads the days it was asked for and no others.
        self.changed_since: datetime | None = None

    @property
    def available_metrics(self) -> frozenset[str]:
        """What this connector can actually deliver right now.

        supported_metrics is a static claim about the platform; this is a live
        statement about this shop and this app's approvals, and the two diverge
        the moment a field is withheld.
        """
        return frozenset(self.supported_metrics) - self.degraded_metrics

    @property
    def external_account(self) -> str:
        return self.shop_domain

    async def aclose(self) -> None:
        """Close the HTTP client, so a caller that syncs once leaves no socket open."""
        await self._client.aclose()

    # ------------------------------------------------------------------ transport

    @property
    def _endpoint(self) -> str:
        return f"https://{self.shop_domain}/admin/api/{API_VERSION}/graphql.json"

    async def _wait_for_budget(self, requested_cost: float) -> int:
        """Sleep only as long as the bucket actually needs to refill.

        Returns how many times we had to wait, which the sync run records: a job
        that is slow because it is being throttled looks identical to a job that
        is slow because it is broken, unless you count.
        """
        waits = 0
        while self._throttle:
            available = self._throttle["currentlyAvailable"]
            maximum = self._throttle["maximumAvailable"]
            restore = max(self._throttle["restoreRate"], 1.0)
            floor = maximum * BUCKET_RESERVE_RATIO

            if available - requested_cost >= floor:
                return waits

            deficit = (floor + requested_cost) - available
            # Never sleep longer than refilling the whole bucket would take; a
            # bigger number means the arithmetic is wrong, not that we should nap.
            delay = min(deficit / restore, maximum / restore)
            waits += 1
            await asyncio.sleep(delay)
            # Assume the refill happened rather than re-querying, then let the
            # next real response correct us. Polling to learn the budget spends
            # the budget.
            self._throttle["currentlyAvailable"] = min(
                maximum, available + delay * restore
            )
        return waits

    async def _graphql(self, query: str, variables: Mapping[str, Any] | None = None) -> tuple[dict, int]:
        """`_graphql_once`, asked again while the shop is busy or out of reach: one refused page must not lose a read of many."""
        for attempt in range(ATTEMPTS):
            try:
                data, waits = await self._graphql_once(query, variables)
                return data, waits + attempt
            except RateLimited as exc:
                delay = exc.retry_after_seconds or float(2 ** attempt)
                if attempt == ATTEMPTS - 1 or delay > LONGEST_WAIT:
                    raise
                await self._sleep(delay)
        raise AssertionError("unreachable")  # pragma: no cover

    async def _graphql_once(self, query: str, variables: Mapping[str, Any] | None = None) -> tuple[dict, int]:
        # Estimate before the first response teaches us the real cost. Page size
        # is the dominant term in Shopify's static analysis.
        estimated = float(self._page_size)
        waits = await self._wait_for_budget(estimated)

        try:
            r = await self._client.post(
                self._endpoint,
                headers={
                    "X-Shopify-Access-Token": self._token if self._token_provider is None else self._token_provider(),
                    "Content-Type": "application/json",
                },
                content=json.dumps({"query": query, "variables": dict(variables or {})}),
            )
        except httpx.HTTPError as exc:
            raise RateLimited(detail=f"transport failure: {type(exc).__name__}") from exc

        # 401 vs 402 vs 403 mean genuinely different things here and conflating
        # them makes a billing problem look like a bug in our auth code.
        if r.status_code == 401:
            if self.grant is not None:
                raise AuthExpired("Shopify refused an access token it had just issued (HTTP 401).")
            raise AuthExpired(
                "Shopify refused the access token (HTTP 401). A token from a Dev Dashboard app ends within 24 hours: give that app's client ID and "
                "client secret, and the connection renews by itself. A token made in the store admin never ends, so a refused one was revoked or its "
                "app removed."
            )
        if r.status_code == 403:
            if "Non-expiring access tokens are no longer accepted" in r.text:
                raise AuthRevoked("Shopify no longer takes a token that never ends from this app. Give the app's client ID and client secret, or a "
                                  "refresh token, instead.")
            raise AuthRevoked("app lacks scope or was uninstalled")
        if r.status_code == 402:
            raise AuthRevoked("shop is frozen or unpaid, no data will be served")
        if r.status_code == 429:
            retry_after = r.headers.get("Retry-After")
            raise RateLimited(
                retry_after_seconds=float(retry_after) if retry_after else None,
                detail="HTTP 429 from Shopify",
            )
        if r.status_code >= 500:
            raise RateLimited(detail=f"Shopify {r.status_code}")
        if r.status_code != 200:
            raise UpstreamBroken(f"unexpected status {r.status_code}: {r.text[:200]}")

        try:
            payload = r.json()
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            raise UpstreamBroken("Shopify answered HTTP 200 with something that is not its data, such as a maintenance page or a sign-in page")

        # Record what Shopify says about the bucket BEFORE handling errors, so a
        # THROTTLED response still teaches us the real budget.
        cost = (payload.get("extensions") or {}).get("cost") or {}
        throttle = cost.get("throttleStatus")
        if throttle:
            self._throttle = {
                "maximumAvailable": float(throttle["maximumAvailable"]),
                "currentlyAvailable": float(throttle["currentlyAvailable"]),
                "restoreRate": float(throttle["restoreRate"]),
            }
            # The actual cost is authoritative and is refunded against the
            # requested cost, so pacing on the request estimate over-throttles.
            self._page_size_cost = cost.get("actualQueryCost")

        # GraphQL reports throttling as a 200 with an error body, which is the
        # single most common way a Shopify integration silently returns nothing.
        errors = payload.get("errors") or []
        for err in errors:
            code = ((err.get("extensions") or {}).get("code") or "").upper()
            if code == "THROTTLED":
                raise RateLimited(detail="GraphQL THROTTLED")
            if code in {"ACCESS_DENIED", "UNAUTHORIZED"}:
                message = str(err.get("message"))
                doc = str((err.get("extensions") or {}).get("documentation") or "")
                # Shopify labels both failures ACCESS_DENIED. The protected-data
                # one is identifiable by the documentation link it carries, which
                # is more reliable than matching prose that can be reworded.
                if "protected-customer-data" in doc or "protected customer data" in message.lower():
                    # the screen tells a person to fill in Shopify's form only when these words say this is that refusal
                    raise ProtectedDataDenied(message if "protected customer data" in message.lower() else "protected customer data: " + message)
                raise AuthRevoked(message)
        if errors and not payload.get("data"):
            raise UpstreamBroken(f"GraphQL errors: {errors[:2]}")

        data = payload.get("data")
        if data is None:
            raise UpstreamBroken("response carried no data block")
        return data, waits

    async def _shop_currency(self) -> str:
        """The currency the shop's money is in, for a window that holds no order to read it from."""
        data, _ = await self._graphql(SHOP_QUERY)
        currency = (data.get("shop") or {}).get("currencyCode")
        if not currency:
            raise UpstreamBroken("shop query returned no currency")
        return currency

    # ------------------------------------------------------------------ public

    async def graphql(self, query: str, variables: Mapping[str, Any] | None = None) -> dict:
        """One paced, error-classified query for a reader of another part of the Admin API (customer profiles, disputes): the same bucket tracking and error taxonomy as `fetch`, the data block returned.
        Asked once: whoever asks here does its own waiting and asking again, and two layers of it would multiply."""
        data, _ = await self._graphql_once(query, variables)
        return data

    async def verify(self) -> str:
        data, _ = await self._graphql(SHOP_QUERY)
        shop = data.get("shop") or {}
        name = shop.get("name")
        if not name:
            raise UpstreamBroken("shop query returned no name")
        return f"{name} ({shop.get('myshopifyDomain')})"

    async def _changed_before(self, first: date, end: date) -> tuple[list[date], int]:
        """The UTC days before `first` that hold an order changed since the last scheduled read, and the calls it took to ask."""
        if self.changed_since is None:
            return [], 0
        since = (self.changed_since - CHANGED_SLACK).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        q = f"updated_at:>='{since}' processed_at:<={first.isoformat()}"
        days: set[date] = set()
        after: str | None = None
        calls = 0
        while True:
            data, _ = await self._graphql(CHANGED_QUERY, {"first": self._page_size, "after": after, "q": q})
            calls += 1
            orders = data.get("orders") or {}
            days.update(day for day in map(_order_day, orders.get("nodes") or []) if end - CHANGED_REACH <= day < first)
            page = orders.get("pageInfo") or {}
            if not page.get("hasNextPage"):
                return sorted(days), calls
            after = page.get("endCursor")

    async def fetch(
        self,
        *,
        window_start: date,
        window_end: date,
        cursor: str | None = None,
    ) -> AsyncIterator[FetchResult]:
        """The window's days, and before them any older day the store has changed an order of since the last scheduled read."""
        older, calls = await self._changed_before(window_start, window_end) if cursor is None else ([], 0)
        if calls:
            yield FetchResult(points=[], cursor=None, api_calls=calls, throttle_waits=0)
        if len(older) > MANY_CHANGED_DAYS:
            window_start, older = older[0], []
        for day in older:
            async for page in self._days(window_start=day, window_end=day + timedelta(days=1)):
                yield page
        async for page in self._days(window_start=window_start, window_end=window_end, cursor=cursor):
            yield page

    async def _days(
        self,
        *,
        window_start: date,
        window_end: date,
        cursor: str | None = None,
    ) -> AsyncIterator[FetchResult]:
        """Aggregate orders into one canonical row per day.

        Aggregation happens HERE rather than in SQL over raw orders because the
        canonical store is daily facts, and keeping per-order rows for every
        platform would mean a different table shape per vendor. The raw payload
        is still attached so a mapping mistake is recoverable.
        """
        # The window is half-open and its days are UTC days, while Shopify reads a
        # bare date in the shop's own time zone. So one day more is asked for on
        # each side and only the orders of the window's UTC days are kept. Without
        # that the first day would be read in part, and a part (or nothing) would
        # be written over its whole figures.
        # Filter on the SAME field we bucket on. Filtering on created_at while
        # bucketing on processed_at silently drops backdated orders: they fall
        # outside the created_at window, so the day they belong to reads as zero
        # rather than as missing.
        q = (
            f"processed_at:>={(window_start - timedelta(days=1)).isoformat()} "
            f"processed_at:<={window_end.isoformat()}"
        )

        daily: dict[date, dict[str, Any]] = {}
        calls = 0
        waits_total = 0
        after = cursor

        while True:
            try:
                data, waits = await self._graphql(
                    ORDERS_QUERY if self._customer_field_allowed else ORDERS_QUERY_NO_CUSTOMER,
                    {"first": self._page_size, "after": after, "q": q},
                )
            except ProtectedDataDenied:
                if not self._customer_field_allowed:
                    # Already stripped to the minimum and still refused, so the
                    # Order object itself is withheld and there is nothing to
                    # degrade to.
                    raise
                # Retry once without the protected field. Latching the flag means
                # one wasted call per connector lifetime, not one per page.
                self._customer_field_allowed = False
                self.degraded_metrics.add("customers")
                continue
            calls += 1
            waits_total += waits

            orders = (data.get("orders") or {})
            nodes = orders.get("nodes") or []
            page = orders.get("pageInfo") or {}

            for node in nodes:
                day = _order_day(node)
                if not window_start <= day < window_end or node.get("test"):
                    continue

                bucket = daily.setdefault(
                    day,
                    {"orders": 0, "gross": 0, "refunds": 0, "currency": None, "customers": set()},
                )

                # What is left of the order after returns and edits. Where money has been refunded, the sale is the order as it was
                # placed (or as it grew), so the refund is taken off once: the current total has already lost a returned item.
                current = ((node.get("currentTotalPriceSet") or {}).get("shopMoney") or {})
                currency = current.get("currencyCode")
                sold = refunded = 0
                if currency:
                    if bucket["currency"] and bucket["currency"] != currency:
                        # Multi-currency shops exist; mixing them into one total
                        # is silently wrong, so refuse rather than average.
                        raise UpstreamBroken(
                            f"two currencies on {day}: {bucket['currency']} and {currency}"
                        )
                    bucket["currency"] = currency
                    sold = _money_to_minor(current.get("amount", "0"), currency)
                    refund = ((node.get("totalRefundedSet") or {}).get("shopMoney") or {}).get("amount")
                    refunded = _money_to_minor(refund, currency) if refund else 0
                    placed = ((node.get("totalPriceSet") or {}).get("shopMoney") or {}).get("amount")
                    if refunded and placed:
                        sold = max(sold, _money_to_minor(placed, currency))
                if node.get("cancelledAt") and not sold and not refunded:
                    continue  # cancelled before any money moved: not a sale and not an order
                bucket["gross"] += sold
                bucket["refunds"] += refunded

                bucket["orders"] += 1
                cust = (node.get("customer") or {}).get("id")
                if cust:
                    bucket["customers"].add(cust)

            after = page.get("endCursor")
            if not page.get("hasNextPage"):
                break
            # Yield partial progress so a later failure resumes here rather than
            # re-fetching the whole window.
            yield FetchResult(points=[], cursor=after, api_calls=calls, throttle_waits=waits_total)
            calls = 0
            waits_total = 0

        # A day with no orders is a figure too: without its row it cannot be told
        # from a day nobody looked at, an average skips it, and a day whose orders
        # were all removed since the last sync keeps its old sales. Only a fetch
        # from the start has seen every order, so only that one may say "none".
        if cursor is None:
            last = min(window_end, datetime.now(timezone.utc).date() + timedelta(days=1))
            quiet = [d for d in (window_start + timedelta(days=i) for i in range((last - window_start).days)) if d not in daily]
            if quiet:
                currency = next((b["currency"] for b in daily.values() if b["currency"]), None)
                if currency is None:
                    currency = await self._shop_currency()
                    calls += 1
                for day in quiet:
                    daily[day] = {"orders": 0, "gross": 0, "refunds": 0, "currency": currency, "customers": set()}

        points: list[CanonicalPoint] = []
        for day, b in sorted(daily.items()):
            cur = b["currency"] or "USD"
            net = b["gross"] - b["refunds"]
            points.append(CanonicalPoint("orders", day, b["orders"], None, {"source": "orders"}))
            points.append(CanonicalPoint("gross_sales", day, b["gross"], cur))
            points.append(CanonicalPoint("refunds", day, b["refunds"], cur))
            points.append(CanonicalPoint("net_sales", day, net, cur))
            if b["orders"]:
                # An average of minor units is still minor units. Rounded half up in
                # whole numbers, the one rule the reports and the dashboard print by.
                points.append(
                    CanonicalPoint("avg_order_value", day, (2 * b["gross"] + b["orders"]) // (2 * b["orders"]), cur)
                )
            if self._customer_field_allowed:
                points.append(
                    CanonicalPoint("customers", day, len(b["customers"]), None,
                                   {"note": "distinct customers on this day, not lifetime"})
                )
            # else: emit nothing. A zero here would be indistinguishable from a
            # day with no buyers, and writing that into a dated snapshot makes a
            # permissions problem look like a business result.

        yield FetchResult(
            points=points, cursor=None, api_calls=calls, throttle_waits=waits_total
        )
