"""Customer profiles with refund, dispute and order-risk counts, from the Shopify Admin GraphQL API, and the Shopify Payments disputes read.

It reads through the repo's own `ShopifyConnector` (`app/connectors/shopify.py`: the paced, cost-tracked, error-classified Admin GraphQL client), so the leaky bucket logic and the ACCESS_DENIED and THROTTLED
handling are the ones already tested there. Written from the pages saved in docs/vendor-contract/shopify (read 2026-12-10):
  * `ShopifyPaymentsDispute`: "A dispute occurs when a buyer questions the legitimacy of a charge with their financial institution." Fields `id`, `amount` (MoneyV2), `createdAt`, `initiatedAt`,
    `evidenceDueBy`, `evidenceSentOn`, `finalizedOn`, `order`, `reasonDetails`, `status` and `type` ("Indicates if this dispute is still in the inquiry phase or has turned into a chargeback").
    Reading one "Requires User must have read_shopify_payments_disputes access".
  * `ShopifyPaymentsAccount.disputes` is "All disputes that originated from a transaction made with the Shopify Payments account", and the `shopifyPaymentsAccount` query "Requires the read_shopify_payments
    or the read_shopify_payments_accounts access scope". The page for the dispute lists a top level `disputes` query too ("Returns a paginated list of all Shopify Payments disputes for the shop"), which
    needs only the disputes scope, so `read_disputes` uses that by default and can read through the account instead (`via="account"`).
  * `Order.risk` is an `OrderRiskSummary` with `recommendation` and `assessments` and "Requires read_orders access scope". `Customer` carries `numberOfOrders` and `amountSpent`.
UNSTATED by the saved pages (the enum value lists are collapsed on them): the values of `DisputeStatus`, `DisputeType` and `OrderRiskRecommendationResult`. The rules below name CHARGEBACK and INQUIRY for a type
and ACCEPT, INVESTIGATE, CANCEL and NONE for a recommendation as this module's own reading of the page text and of the one live answer seen (`NONE`); a value it does not know counts as nothing and is kept as
text on the profile. `numberOfOrders` arrives as a string (a UnsignedInt64) and money as a decimal string.

PRIVACY: a profile is keyed by the customer's Shopify id and holds counts and amounts. It reads no email, name or address (the email is protected customer data, and nothing here needs it).
WHAT A PROFILE IS NOT: a verdict on a person. `risk` is a flag for a human to look at, from three signals (a chargeback, an order Shopify's own risk summary says to cancel or investigate, a high refund rate
over enough orders), each a field of `RiskPolicy`.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Awaitable, Callable, Mapping

from app.connectors.base import RateLimited, UpstreamBroken
from app.connectors.shopify import ShopifyConnector, _money_to_minor

LOW, REVIEW, HIGH = "LOW", "REVIEW", "HIGH"

CUSTOMERS_QUERY = """
query CustomerProfiles($first: Int!, $after: String, $q: String) {
  customers(first: $first, after: $after, query: $q) {
    pageInfo { hasNextPage endCursor }
    nodes {
      id
      numberOfOrders
      amountSpent { amount currencyCode }
      orders(first: 50, sortKey: CREATED_AT, reverse: true) {
        pageInfo { hasNextPage }
        nodes {
          id
          createdAt
          displayFinancialStatus
          totalPriceSet { shopMoney { amount currencyCode } }
          totalRefundedSet { shopMoney { amount currencyCode } }
          risk { recommendation }
        }
      }
    }
  }
}
"""

_DISPUTE_FIELDS = "id status type initiatedAt evidenceDueBy finalizedOn amount { amount currencyCode } reasonDetails { reason networkReasonCode } order { id name totalPriceSet { shopMoney { amount currencyCode } } }"

DISPUTES_QUERY = """
query Disputes($first: Int!, $after: String) {
  disputes(first: $first, after: $after) {
    pageInfo { hasNextPage endCursor }
    nodes { %s }
  }
}
""" % _DISPUTE_FIELDS

ACCOUNT_DISPUTES_QUERY = """
query AccountDisputes($first: Int!, $after: String) {
  shopifyPaymentsAccount {
    id
    disputes(first: $first, after: $after) {
      pageInfo { hasNextPage endCursor }
      nodes { %s }
    }
  }
}
""" % _DISPUTE_FIELDS

MAX_PAGES = 200


@dataclass(frozen=True)
class Dispute:
    id: str
    order_id: str | None
    type: str  #: as Shopify sent it (CHARGEBACK or INQUIRY by the page text)
    status: str
    amount: int  #: minor units
    currency: str
    initiated_at: str | None
    evidence_due_by: str | None
    finalized_on: str | None
    reason: str | None
    order_name: str | None = None  #: the order number as the shop writes it, "#1001"
    order_total: int | None = None  #: minor units, only when the order is in the dispute's currency

    @property
    def is_chargeback(self) -> bool:
        return self.type.upper() == "CHARGEBACK"

    @property
    def is_open(self) -> bool:
        """Not yet resolved: Shopify gives a `finalizedOn` date to a resolved dispute and null before."""
        return self.finalized_on is None


@dataclass(frozen=True)
class RiskPolicy:
    #: A refund rate at or over this percent, over at least `min_orders_for_rate` orders, asks for a look.
    refund_rate_pct: int = 30
    min_orders_for_rate: int = 3

    def __post_init__(self) -> None:
        if isinstance(self.refund_rate_pct, bool) or not isinstance(self.refund_rate_pct, int) or not 1 <= self.refund_rate_pct <= 100:
            raise ValueError("refund_rate_pct must be a whole number from 1 to 100")
        if isinstance(self.min_orders_for_rate, bool) or not isinstance(self.min_orders_for_rate, int) or self.min_orders_for_rate < 1:
            raise ValueError("min_orders_for_rate must be a whole number of at least 1")


@dataclass(frozen=True)
class CustomerProfile:
    customer_id: str
    currency: str
    lifetime_orders: int  #: `numberOfOrders`
    lifetime_spent: int  #: `amountSpent`, minor units
    orders_read: int  #: the orders this read saw (the 50 newest)
    orders_truncated: bool
    ordered_total: int  #: sum of `totalPriceSet` over the orders read
    refunded_orders: int
    refunded_total: int
    disputes: int
    chargebacks: int
    open_disputes: int
    disputed_total: int
    risky_orders: int  #: orders whose risk recommendation is INVESTIGATE or CANCEL
    cancel_orders: int  #: orders whose recommendation is CANCEL
    risk: str
    reasons: tuple[str, ...]


@dataclass
class ProfileRead:
    profiles: list[CustomerProfile] = field(default_factory=list)
    #: Disputes whose order is not among the orders read (an older order, or a customer outside the query): counted, never dropped.
    unattributed: list[Dispute] = field(default_factory=list)
    disputes_read: int = 0


# --------------------------------------------------------------------------------------------- reading
async def _call(connector: ShopifyConnector, query: str, variables: Mapping[str, Any], *, retries: int, sleep: Callable[[float], Awaitable[None]]) -> dict:
    """One query, with a bounded retry of a throttle (the connector raises RateLimited; every other error class is not retried)."""
    for attempt in range(retries + 1):
        try:
            return await connector.graphql(query, variables)
        except RateLimited as err:
            if attempt >= retries:
                raise
            await sleep(err.retry_after_seconds if err.retry_after_seconds is not None else 1.0 * (attempt + 1))
    raise AssertionError("unreachable")


async def _pages(connector: ShopifyConnector, query: str, variables: dict[str, Any], pick: Callable[[dict], dict | None], *, retries: int,
                 sleep: Callable[[float], Awaitable[None]]) -> AsyncIterator[dict]:
    after: str | None = None
    seen: set[str] = set()
    for _ in range(MAX_PAGES):
        data = await _call(connector, query, {**variables, "after": after}, retries=retries, sleep=sleep)
        connection = pick(data)
        if connection is None:
            raise UpstreamBroken("the answer holds no connection to read")
        for node in connection.get("nodes") or []:
            yield node
        info = connection.get("pageInfo") or {}
        after = info.get("endCursor")
        if not info.get("hasNextPage"):
            return
        if not after or after in seen:
            raise UpstreamBroken("the cursor did not advance")
        seen.add(after)
    raise UpstreamBroken("the listing never ended after %d pages" % MAX_PAGES)


def _money(block: Mapping[str, Any] | None, what: str) -> tuple[int, str]:
    shop = (block or {}).get("shopMoney") if isinstance(block, Mapping) and "shopMoney" in block else block
    if not isinstance(shop, Mapping) or shop.get("amount") is None or not shop.get("currencyCode"):
        raise UpstreamBroken("%s has no amount and currency" % what)
    amount = _money_to_minor(shop["amount"], str(shop["currencyCode"]))
    if amount < 0:
        raise UpstreamBroken("%s is negative" % what)
    return amount, str(shop["currencyCode"]).upper()


def _count(value: Any, what: str) -> int:
    try:
        number = int(str(value))
    except (TypeError, ValueError):
        raise UpstreamBroken("%s is not a whole number" % what) from None
    if number < 0:
        raise UpstreamBroken("%s is negative" % what)
    return number


def parse_dispute(node: Mapping[str, Any]) -> Dispute:
    if not node.get("id"):
        raise UpstreamBroken("a dispute has no id")
    amount, currency = _money(node.get("amount"), "dispute %s amount" % node["id"])
    order = node.get("order") if isinstance(node.get("order"), Mapping) else None
    reason = node.get("reasonDetails") if isinstance(node.get("reasonDetails"), Mapping) else {}
    priced = ((order or {}).get("totalPriceSet") or {}).get("shopMoney")
    total, total_currency = _money(priced, "dispute %s order total" % node["id"]) if priced else (None, None)
    return Dispute(order_total=total if total_currency == currency else None, id=str(node["id"]), order_id=str(order["id"]) if order and order.get("id") else None, type=str(node.get("type") or ""), status=str(node.get("status") or ""),
                   amount=amount, currency=currency, initiated_at=node.get("initiatedAt"), evidence_due_by=node.get("evidenceDueBy"), finalized_on=node.get("finalizedOn"),
                   reason=reason.get("reason") if isinstance(reason, Mapping) else None, order_name=str(order["name"]) if order and order.get("name") else None)


async def read_disputes(connector: ShopifyConnector, *, via: str = "top_level", page_size: int = 50, retries: int = 3, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> list[Dispute]:
    """Every Shopify Payments dispute of the shop. `via="top_level"` uses the `disputes` query (scope read_shopify_payments_disputes); `via="account"` goes through
    `shopifyPaymentsAccount.disputes` (scope read_shopify_payments or read_shopify_payments_accounts); a shop with no Payments account answers an empty list on the first and null on the second."""
    if via == "top_level":
        query, pick = DISPUTES_QUERY, lambda d: d.get("disputes")
    elif via == "account":
        query, pick = ACCOUNT_DISPUTES_QUERY, lambda d: (d.get("shopifyPaymentsAccount") or {}).get("disputes") if d.get("shopifyPaymentsAccount") else {"nodes": [], "pageInfo": {}}
    else:
        raise ValueError('via must be "top_level" or "account"')
    return [parse_dispute(n) async for n in _pages(connector, query, {"first": page_size}, pick, retries=retries, sleep=sleep)]


def profile_of(node: Mapping[str, Any], disputes: list[Dispute], policy: RiskPolicy) -> CustomerProfile:
    """One customer node and the disputes of its orders to a profile."""
    cid = str(node.get("id") or "")
    if not cid:
        raise UpstreamBroken("a customer has no id")
    spent, currency = _money(node.get("amountSpent"), "amount spent of %s" % cid)
    orders_block = node.get("orders") if isinstance(node.get("orders"), Mapping) else {}
    orders = list(orders_block.get("nodes") or [])
    ordered = refunded = 0
    refunded_orders = risky = cancel = 0
    for o in orders:
        total, cur = _money(o.get("totalPriceSet"), "order %s total" % o.get("id"))
        back, cur2 = _money(o.get("totalRefundedSet"), "order %s refunded" % o.get("id"))
        if {cur, cur2} - {currency} and orders:
            raise UpstreamBroken("customer %s has orders in two currencies" % cid)
        ordered += total
        refunded += back
        refunded_orders += 1 if back > 0 else 0
        rec = str(((o.get("risk") or {}).get("recommendation")) or "").upper()
        risky += 1 if rec in ("INVESTIGATE", "CANCEL") else 0
        cancel += 1 if rec == "CANCEL" else 0
    chargebacks = sum(1 for d in disputes if d.is_chargeback)
    reasons: list[str] = []
    level = LOW
    if chargebacks:
        level = HIGH
        reasons.append("%d chargeback%s" % (chargebacks, "" if chargebacks == 1 else "s"))
    if cancel:
        level = HIGH
        reasons.append("%d order%s Shopify's risk summary says to cancel" % (cancel, "" if cancel == 1 else "s"))
    if risky - cancel:
        level = level if level == HIGH else REVIEW
        reasons.append("%d order%s to investigate" % (risky - cancel, "" if risky - cancel == 1 else "s"))
    if disputes and not chargebacks:
        level = level if level == HIGH else REVIEW
        reasons.append("%d dispute%s still an inquiry" % (len(disputes), "" if len(disputes) == 1 else "s"))
    if len(orders) >= policy.min_orders_for_rate and refunded_orders * 100 >= policy.refund_rate_pct * len(orders):
        level = level if level == HIGH else REVIEW
        reasons.append("%d of %d orders refunded" % (refunded_orders, len(orders)))
    return CustomerProfile(
        customer_id=cid, currency=currency, lifetime_orders=_count(node.get("numberOfOrders", 0), "numberOfOrders of %s" % cid), lifetime_spent=spent, orders_read=len(orders),
        orders_truncated=bool((orders_block.get("pageInfo") or {}).get("hasNextPage")), ordered_total=ordered, refunded_orders=refunded_orders, refunded_total=refunded, disputes=len(disputes),
        chargebacks=chargebacks, open_disputes=sum(1 for d in disputes if d.is_open), disputed_total=sum(d.amount for d in disputes), risky_orders=risky, cancel_orders=cancel, risk=level,
        reasons=tuple(reasons))


async def read_customer_profiles(connector: ShopifyConnector, *, policy: RiskPolicy | None = None, query: str | None = None, limit: int | None = None, page_size: int = 10,
                                 with_disputes: bool = True, disputes_via: str = "top_level", retries: int = 3, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> ProfileRead:
    """Customers (up to `limit`, filtered by a Shopify search `query`), each with its 50 newest orders, joined to the shop's disputes by order id.

    Disputes are read for the whole shop and joined to the orders read; a dispute whose order is not among them goes to `unattributed`, so no dispute is lost to the join. A shop whose token lacks the
    disputes scope raises the connector's AuthRevoked with Shopify's message; pass `with_disputes=False` to profile without them."""
    policy = policy or RiskPolicy()
    result = ProfileRead()
    disputes = await read_disputes(connector, via=disputes_via, retries=retries, sleep=sleep) if with_disputes else []
    result.disputes_read = len(disputes)
    by_order: dict[str, list[Dispute]] = {}
    for d in disputes:
        if d.order_id:
            by_order.setdefault(d.order_id, []).append(d)
    attributed: set[str] = set()
    variables: dict[str, Any] = {"first": page_size, "q": query}
    async for node in _pages(connector, CUSTOMERS_QUERY, variables, lambda d: d.get("customers"), retries=retries, sleep=sleep):
        mine: list[Dispute] = []
        for o in (node.get("orders") or {}).get("nodes") or []:
            for d in by_order.get(str(o.get("id")), []):
                if d.id not in attributed:
                    attributed.add(d.id)
                    mine.append(d)
        result.profiles.append(profile_of(node, mine, policy))
        if limit is not None and len(result.profiles) >= limit:
            break
    result.unattributed = [d for d in disputes if d.id not in attributed]
    return result
