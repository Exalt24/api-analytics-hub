"""The daily work on Shopify Payments disputes: what is due first, what evidence each kind needs, and how the disputes have gone.

It sits on top of `shopify_risk.read_disputes` (the paced, error-classified read of `ShopifyPaymentsDispute`) and adds three things a person handling chargebacks needs every day:

  * `deadline_queue`: the disputes that still need a response, ranked by `evidenceDueBy`, in four buckets (OVERDUE, DUE_SOON, ON_TRACK, NO_DEADLINE) plus BAD_DEADLINE for a date that does not parse.
  * `evidence_checklist` and `evidence_packet`: for the reason the cardholder's bank gave, the pieces of evidence worth sending, and which of them the order already holds.
  * `dispute_stats`: counts by status, type and reason, the win rate over decided disputes, the money at stake, recovered and lost per currency, and the dispute rate per 1,000 orders.

Written from the pages saved in docs/vendor-contract/shopify (read 2026-12-13): `DisputeStatus` is ACCEPTED, LOST, NEEDS_RESPONSE, PREVENTED, UNDER_REVIEW, WON and the deprecated CHARGE_REFUNDED;
`DisputeType` is CHARGEBACK or INQUIRY; `ShopifyPaymentsDisputeReason` is BANK_CANNOT_PROCESS, CREDIT_NOT_PROCESSED, CUSTOMER_INITIATED, DEBIT_NOT_AUTHORIZED, DUPLICATE, FRAUDULENT, GENERAL,
INCORRECT_ACCOUNT_DETAILS, INSUFFICIENT_FUNDS, NONCOMPLIANT, PRODUCT_NOT_RECEIVED, PRODUCT_UNACCEPTABLE, SUBSCRIPTION_CANCELLED and UNRECOGNIZED. A value the saved pages do not list is never
dropped: a status it does not know is returned in `DeskReport.unrecognised`, and an unknown reason gets the general checklist with `known=False`.

WHAT THE CHECKLISTS ARE: this module's own working lists of what a card issuer usually wants to see for each kind of claim, not Shopify's rules and not a promise that a dispute is won. A list is a
prompt for a person who decides what to send.
WHAT THE STATS ARE NOT: a forecast. The win rate counts WON against WON, LOST and ACCEPTED (a merchant that accepts a dispute concedes it), and says None while nothing is decided.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Awaitable, Callable, Iterable

from app.connectors.shopify import ShopifyConnector
from app.orchestration.shopify_risk import Dispute, read_disputes

NEEDS_RESPONSE, UNDER_REVIEW = "NEEDS_RESPONSE", "UNDER_REVIEW"
WON, LOST, ACCEPTED = "WON", "LOST", "ACCEPTED"
KNOWN_STATUSES = frozenset({ACCEPTED, LOST, NEEDS_RESPONSE, "PREVENTED", UNDER_REVIEW, WON, "CHARGE_REFUNDED"})
CONCEDED = frozenset({LOST, ACCEPTED})
STILL_OPEN = frozenset({NEEDS_RESPONSE, UNDER_REVIEW})

OVERDUE, DUE_SOON, ON_TRACK, NO_DEADLINE, BAD_DEADLINE = "OVERDUE", "DUE_SOON", "ON_TRACK", "NO_DEADLINE", "BAD_DEADLINE"
_BUCKET_RANK = {BAD_DEADLINE: 0, OVERDUE: 1, DUE_SOON: 2, ON_TRACK: 3, NO_DEADLINE: 4}


# ------------------------------------------------------------------------------------------ deadline queue
@dataclass(frozen=True)
class QueueItem:
    dispute: Dispute
    bucket: str
    hours_left: int | None  #: whole hours, rounded down; negative once the deadline has passed; None without a readable deadline


def _parse_moment(value: str | None) -> datetime | None:
    """An ISO 8601 moment as Shopify sends it (`2026-12-20T08:00:00Z` or with an offset). A moment with no offset is read as UTC; text that is not a date is None."""
    if not value:
        return None
    text = str(value).strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=timezone.utc)


def deadline_queue(disputes: Iterable[Dispute], *, now: datetime, soon_hours: int = 72) -> list[QueueItem]:
    """Disputes in NEEDS_RESPONSE, most urgent first. A dispute already under review, decided or prevented needs no evidence and is not queued.

    `now` must carry a timezone (a naive clock would be read against a deadline in another zone). A dispute with no `evidenceDueBy` is kept at the end and one whose date does not parse goes FIRST,
    since an unreadable deadline can hide an urgent one."""
    if now.tzinfo is None:
        raise ValueError("now must carry a timezone")
    if isinstance(soon_hours, bool) or not isinstance(soon_hours, int) or soon_hours < 1:
        raise ValueError("soon_hours must be a whole number of at least 1")
    queue: list[QueueItem] = []
    for d in disputes:
        if d.status.upper() != NEEDS_RESPONSE:
            continue
        if d.evidence_due_by is None:
            queue.append(QueueItem(d, NO_DEADLINE, None))
            continue
        due = _parse_moment(d.evidence_due_by)
        if due is None:
            queue.append(QueueItem(d, BAD_DEADLINE, None))
            continue
        seconds = (due - now).total_seconds()
        hours = int(seconds // 3600)  # floor: 59 minutes left is 0 hours, 1 minute past is -1
        bucket = OVERDUE if seconds < 0 else DUE_SOON if hours < soon_hours else ON_TRACK
        queue.append(QueueItem(d, bucket, hours))
    queue.sort(key=lambda q: (_BUCKET_RANK[q.bucket], q.hours_left if q.hours_left is not None else 0, q.dispute.id))
    return queue


# ------------------------------------------------------------------------------------- evidence checklists
#: key -> what to gather. `OrderFacts.holds` says which of them an order holds.
EVIDENCE = {
    "order_confirmation": "the order confirmation with the date, items and amount",
    "tracking": "the carrier tracking number for every shipment",
    "delivery_proof": "proof of delivery: the carrier's delivered scan with its date, ideally a signature or photo",
    "avs_cvv": "the card address (AVS) and security code (CVV) check results",
    "customer_ip": "the IP address the order was placed from, next to the billing and shipping country",
    "refund_record": "the refund or credit record, with its date and amount",
    "customer_messages": "the messages with the customer about the order",
    "policy_url": "a link to the refund, shipping and cancellation policy the customer saw at checkout",
}

#: reason -> evidence keys in the order they are worth gathering. Empty means the claim is the bank's or the customer's own and there is nothing of ours to send first.
_BY_REASON: dict[str, tuple[str, ...]] = {
    "FRAUDULENT": ("order_confirmation", "avs_cvv", "customer_ip", "tracking", "delivery_proof", "customer_messages"),
    "UNRECOGNIZED": ("order_confirmation", "customer_messages", "delivery_proof", "customer_ip"),
    "PRODUCT_NOT_RECEIVED": ("order_confirmation", "tracking", "delivery_proof", "customer_messages", "policy_url"),
    "PRODUCT_UNACCEPTABLE": ("order_confirmation", "delivery_proof", "customer_messages", "policy_url", "refund_record"),
    "CREDIT_NOT_PROCESSED": ("refund_record", "order_confirmation", "customer_messages", "policy_url"),
    "DUPLICATE": ("order_confirmation", "refund_record", "customer_messages"),
    "SUBSCRIPTION_CANCELLED": ("order_confirmation", "customer_messages", "policy_url", "refund_record"),
    "NONCOMPLIANT": ("order_confirmation", "avs_cvv", "delivery_proof"),
    "CUSTOMER_INITIATED": ("customer_messages", "order_confirmation"),
    "GENERAL": ("customer_messages", "order_confirmation", "delivery_proof"),
    "BANK_CANNOT_PROCESS": (),
    "DEBIT_NOT_AUTHORIZED": (),
    "INCORRECT_ACCOUNT_DETAILS": (),
    "INSUFFICIENT_FUNDS": (),
}
_GENERAL = _BY_REASON["GENERAL"]


@dataclass(frozen=True)
class Checklist:
    reason: str
    known: bool  #: False when the reason is not one the saved Shopify page lists (the general list is given)
    keys: tuple[str, ...]
    contact_customer_first: bool  #: Shopify's own advice for CUSTOMER_INITIATED and GENERAL: ask the customer why before anything else


def evidence_checklist(reason: str | None) -> Checklist:
    name = (reason or "").strip().upper()
    if name in _BY_REASON:
        return Checklist(name, True, _BY_REASON[name], name in ("CUSTOMER_INITIATED", "GENERAL"))
    return Checklist(name or "UNSPECIFIED", False, _GENERAL, True)


@dataclass(frozen=True)
class OrderFacts:
    """What the shop already holds about the disputed order. Every field may be empty; an empty one is a gap in the packet, never a guess.

    An item is HELD only when the thing itself is here: the tracking numbers, the carrier's delivery report, the two check results, the address, the policy link. The order
    confirmation, the refund record and the messages are documents this module is never given. A date, an amount or a count about one of them is NOTED, and the item stays missing."""
    ordered_at: str | None = None
    tracking_numbers: tuple[str, ...] = ()
    delivered_at: str | None = None  #: a delivery date a person typed: a note, not proof
    delivery_reported: str | None = None  #: when the carrier's "delivered" reached the hub, once every parcel followed for the order has one
    avs_result: str | None = None
    cvv_result: str | None = None
    customer_ip: str | None = None
    refunded_total: int = 0  #: minor units
    customer_messages: int = 0  #: how many there are, not the messages
    policy_url: str | None = None

    def holds(self, key: str) -> bool:
        if key in ("order_confirmation", "refund_record", "customer_messages"):
            return False
        if key == "tracking":
            return bool(self.tracking_numbers)
        if key == "delivery_proof":
            return bool(self.delivery_reported)
        if key == "avs_cvv":
            return bool(self.avs_result) and bool(self.cvv_result)
        if key == "customer_ip":
            return bool(self.customer_ip)
        if key == "policy_url":
            return bool(self.policy_url)
        raise KeyError(key)

    def noted(self, key: str) -> bool:
        """True when something is recorded ABOUT an item that is not itself held."""
        if self.holds(key):
            return False
        about = {"order_confirmation": self.ordered_at, "delivery_proof": self.delivered_at, "refund_record": self.refunded_total > 0,
                 "customer_messages": self.customer_messages > 0}
        return bool(about.get(key))


@dataclass(frozen=True)
class EvidencePacket:
    dispute_id: str
    reason: str
    known_reason: bool
    contact_customer_first: bool
    have: tuple[str, ...]
    missing: tuple[str, ...]
    noted: tuple[str, ...]  #: the missing items something is recorded about. There is no "complete": every list names a document that is attached outside this desk


def evidence_packet(dispute: Dispute, facts: OrderFacts) -> EvidencePacket:
    """The checklist for the dispute's reason set against what the order holds."""
    lst = evidence_checklist(dispute.reason)
    have = tuple(k for k in lst.keys if facts.holds(k))
    missing = tuple(k for k in lst.keys if not facts.holds(k))
    return EvidencePacket(dispute.id, lst.reason, lst.known, lst.contact_customer_first, have, missing, tuple(k for k in missing if facts.noted(k)))


# ------------------------------------------------------------------------------------------------ stats
@dataclass(frozen=True)
class DisputeStats:
    total: int
    by_status: dict[str, int]
    by_type: dict[str, int]
    by_reason: dict[str, int]
    top_reasons: tuple[tuple[str, int], ...]  #: most frequent first, ties by name: the root causes to look at
    decided: int  #: WON + LOST + ACCEPTED
    win_rate_pct: int | None  #: whole percent, rounded down; None while nothing is decided
    at_stake: dict[str, int]  #: currency -> minor units still NEEDS_RESPONSE or UNDER_REVIEW
    recovered: dict[str, int]  #: currency -> minor units of WON disputes
    lost: dict[str, int]  #: currency -> minor units of LOST and ACCEPTED disputes
    per_1000_orders: int | None  #: whole disputes per 1,000 orders, rounded down; None without an order count


def dispute_stats(disputes: Iterable[Dispute], *, orders_in_period: int | None = None) -> DisputeStats:
    if orders_in_period is not None and (isinstance(orders_in_period, bool) or not isinstance(orders_in_period, int) or orders_in_period < 0):
        raise ValueError("orders_in_period must be a whole number of 0 or more")
    items = list(disputes)
    by_status: dict[str, int] = {}
    by_type: dict[str, int] = {}
    by_reason: dict[str, int] = {}
    at_stake: dict[str, int] = {}
    recovered: dict[str, int] = {}
    lost: dict[str, int] = {}
    for d in items:
        status = d.status.upper() or "UNKNOWN"
        by_status[status] = by_status.get(status, 0) + 1
        kind = d.type.upper() or "UNKNOWN"
        by_type[kind] = by_type.get(kind, 0) + 1
        why = (d.reason or "UNSPECIFIED").upper()
        by_reason[why] = by_reason.get(why, 0) + 1
        bucket = at_stake if status in STILL_OPEN else recovered if status == WON else lost if status in CONCEDED else None
        if bucket is not None:
            bucket[d.currency] = bucket.get(d.currency, 0) + d.amount
    decided = by_status.get(WON, 0) + by_status.get(LOST, 0) + by_status.get(ACCEPTED, 0)
    win_rate = (by_status.get(WON, 0) * 100) // decided if decided else None
    rate = (len(items) * 1000) // orders_in_period if orders_in_period else None
    top = tuple(sorted(by_reason.items(), key=lambda kv: (-kv[1], kv[0])))
    return DisputeStats(len(items), by_status, by_type, by_reason, top, decided, win_rate, at_stake, recovered, lost, rate)


# ------------------------------------------------------------------------------------------------- the desk
@dataclass
class DeskReport:
    queue: list[QueueItem]
    stats: DisputeStats
    #: Disputes whose status is not one the saved page lists: shown, never counted as handled.
    unrecognised: list[Dispute] = field(default_factory=list)


def build_desk(disputes: Iterable[Dispute], *, now: datetime, soon_hours: int = 72, orders_in_period: int | None = None) -> DeskReport:
    items = list(disputes)
    return DeskReport(deadline_queue(items, now=now, soon_hours=soon_hours), dispute_stats(items, orders_in_period=orders_in_period),
                      [d for d in items if d.status.upper() not in KNOWN_STATUSES])


async def read_desk(connector: ShopifyConnector, *, now: datetime | None = None, soon_hours: int = 72, orders_in_period: int | None = None, via: str = "top_level",
                    retries: int = 3, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> DeskReport:
    """Read every dispute of the shop and build the desk from them. `now` defaults to the clock in UTC."""
    disputes = await read_disputes(connector, via=via, retries=retries, sleep=sleep)
    return build_desk(disputes, now=now or datetime.now(timezone.utc), soon_hours=soon_hours, orders_in_period=orders_in_period)
