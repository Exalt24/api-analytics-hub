"""Which shipped orders need chasing, and how each carrier performs: pure rules over a list of shipments, no database and no network.

A shipment is one tracking number. Its status words are 17TRACK's (the same ones app/orchestration/track17.py reads and ship_flow.py acts on), so a status push stored by that flow
or a tracking export can feed this report. Open means not delivered. An open shipment gets the first finding that applies, in this order:

  problem   the carrier reports Exception or DeliveryFailure (damaged, refused, address trouble: a person has to act)
  missing   the status is NotFound and the shipment is at least `missing_days` old: the carrier has never scanned it
  stuck     no tracking event for `stuck_days` or more (or none at all since it shipped, counted from the ship date)
  late      older than its promised days (the order's own promise, else `late_days`) and still moving

A delivered shipment is never a finding. Carrier performance is read from delivered shipments only (transit days = delivered minus shipped): the median, the 90th percentile by nearest
rank, and the share that arrived after its promise. Open shipments that are already past their promise are counted beside it, so a carrier that loses parcels does not look fast
because only its good ones ever arrived.

Shipping spend: a row may carry `shipping_cost` and `currency`. Money is an integer in minor units (4.20 USD is 420), a figure with more digits than the currency has is refused rather
than rounded, one file never adds two currencies, and a shipment with no cost is left out of the average, never counted as zero. Per carrier the report prints the total and the average
per costed shipment (rounded half up); the open shipments count too, because the money is spent when the parcel ships.
"""
from __future__ import annotations

import csv
import io
import math
import statistics
from dataclasses import dataclass
from datetime import date

PROBLEM_STATUSES = frozenset({"Exception", "DeliveryFailure"})
FINDING_ORDER = ("problem", "missing", "stuck", "late")


@dataclass(frozen=True)
class Shipment:
    order_ref: str
    tracking: str
    carrier: str
    status: str
    shipped_on: date
    last_event_on: date | None = None
    delivered_on: date | None = None
    promised_days: int | None = None
    shipping_cost_minor: int | None = None   # what the shop paid to ship it, in minor units (cents), with the currency beside it
    currency: str | None = None


#: Digits after the point for each currency the file may use. Any other currency is refused rather than guessed.
EXPONENT = {"USD": 2, "EUR": 2, "GBP": 2, "AUD": 2, "CAD": 2, "SGD": 2, "PHP": 2, "CNY": 2, "JPY": 0, "KRW": 0}


@dataclass(frozen=True)
class Params:
    stuck_days: int = 5
    missing_days: int = 7
    late_days: int = 14


@dataclass(frozen=True)
class Finding:
    shipment: Shipment
    kind: str
    age_days: int
    quiet_days: int
    reason: str


@dataclass(frozen=True)
class CarrierStats:
    carrier: str
    delivered: int
    median_days: float | None
    p90_days: int | None
    late_share: float | None
    open_past_promise: int
    costed: int = 0                      # shipments of this carrier that carry a shipping cost (open ones included: the money is spent when it ships)
    cost_total_minor: int = 0
    cost_avg_minor: int | None = None    # per costed shipment, rounded half up
    currency: str | None = None


def promise_of(shipment: Shipment, params: Params) -> int:
    return shipment.promised_days if shipment.promised_days is not None else params.late_days


def is_open(shipment: Shipment) -> bool:
    return shipment.delivered_on is None and shipment.status != "Delivered"


def quiet_days(shipment: Shipment, as_of: date) -> int:
    """Days since the last tracking event; a shipment with no event yet is quiet since it shipped."""
    return (as_of - (shipment.last_event_on or shipment.shipped_on)).days


def classify(shipment: Shipment, as_of: date, params: Params) -> Finding | None:
    if not is_open(shipment):
        return None
    age = (as_of - shipment.shipped_on).days
    quiet = quiet_days(shipment, as_of)
    if shipment.status in PROBLEM_STATUSES:
        return Finding(shipment, "problem", age, quiet, "the carrier reports %s" % shipment.status)
    if shipment.status == "NotFound" and age >= params.missing_days:
        return Finding(shipment, "missing", age, quiet, "the carrier has no record of it %d days after it shipped" % age)
    if quiet >= params.stuck_days:
        return Finding(shipment, "stuck", age, quiet, "no tracking event for %d days" % quiet)
    promise = promise_of(shipment, params)
    if age > promise:
        return Finding(shipment, "late", age, quiet, "%d days since it shipped against a promise of %d" % (age, promise))
    return None


def findings(shipments: list[Shipment], as_of: date, params: Params = Params()) -> list[Finding]:
    """Every finding, problems first, then the longest quiet or oldest first, then by order reference so the order never depends on the input order."""
    out = [f for f in (classify(s, as_of, params) for s in shipments) if f is not None]
    out.sort(key=lambda f: (FINDING_ORDER.index(f.kind), -f.quiet_days, -f.age_days, f.shipment.order_ref, f.shipment.tracking))
    return out


def percentile_nearest_rank(values: list[int], pct: int) -> int:
    ordered = sorted(values)
    return ordered[max(math.ceil(pct / 100 * len(ordered)), 1) - 1]


def carrier_stats(shipments: list[Shipment], as_of: date, params: Params = Params()) -> list[CarrierStats]:
    carriers = sorted({s.carrier for s in shipments})
    out = []
    for carrier in carriers:
        mine = [s for s in shipments if s.carrier == carrier]
        delivered = [s for s in mine if not is_open(s) and s.delivered_on is not None]
        days = [(s.delivered_on - s.shipped_on).days for s in delivered]
        late = [s for s in delivered if (s.delivered_on - s.shipped_on).days > promise_of(s, params)]
        past = [s for s in mine if is_open(s) and (as_of - s.shipped_on).days > promise_of(s, params)]
        costs = [s.shipping_cost_minor for s in mine if s.shipping_cost_minor is not None]
        currencies = {s.currency for s in mine if s.shipping_cost_minor is not None}
        if len(currencies) > 1:
            raise ValueError("carrier %s has shipping costs in more than one currency: %s" % (carrier, ", ".join(sorted(currencies))))
        out.append(CarrierStats(
            carrier=carrier, delivered=len(days),
            median_days=statistics.median(days) if days else None,
            p90_days=percentile_nearest_rank(days, 90) if days else None,
            late_share=(len(late) / len(days)) if days else None,
            open_past_promise=len(past),
            costed=len(costs), cost_total_minor=sum(costs),
            cost_avg_minor=((2 * sum(costs) + len(costs)) // (2 * len(costs))) if costs else None,
            currency=next(iter(currencies)) if currencies else None))
    return out


COLUMNS = ("order_ref", "tracking", "carrier", "status", "shipped_on", "last_event_on", "delivered_on", "promised_days", "shipping_cost", "currency")


def money_minor(text: str, currency: str) -> int:
    """'4.20' in USD is 420; a currency without cents takes whole units; a figure with more digits than the currency has is refused, never rounded."""
    if currency not in EXPONENT:
        raise ValueError("currency %r is not one of %s" % (currency, ", ".join(sorted(EXPONENT))))
    from decimal import Decimal, InvalidOperation
    try:
        value = Decimal(text.strip())
    except InvalidOperation as exc:
        raise ValueError("shipping_cost is not a number: %r" % text) from exc
    if not value.is_finite() or value < 0:
        raise ValueError("shipping_cost must be zero or more: %r" % text)
    scaled = value * (10 ** EXPONENT[currency])
    if scaled != scaled.to_integral_value():
        raise ValueError("shipping_cost %r has more digits than %s allows" % (text, currency))
    return int(scaled)


def format_money(minor: int, currency: str) -> str:
    exp = EXPONENT[currency]
    if exp == 0:
        return "%d %s" % (minor, currency)
    return "%d.%0*d %s" % (minor // 10 ** exp, exp, minor % 10 ** exp, currency)


def _day(text: str, name: str) -> date | None:
    text = (text or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError("%s is not a date (use YYYY-MM-DD): %r" % (name, text)) from exc


def parse_csv(text: str, as_of: date) -> list[Shipment]:
    """Read a shipments export. A bad row is refused with its row number, never skipped: a dropped row is a shipment nobody chases."""
    # Excel's "CSV UTF-8" starts with a mark that would otherwise become part of the first column's name
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    missing = [c for c in ("order_ref", "tracking", "carrier", "status", "shipped_on") if c not in (reader.fieldnames or [])]
    if missing:
        raise ValueError("the file has no column named %s" % ", ".join(missing))
    out: list[Shipment] = []
    problems: list[str] = []
    for number, row in enumerate(reader, start=2):
        if not any(str(v or "").strip() for v in row.values()):
            continue  # cells cleared in a spreadsheet leave a row of commas
        try:
            shipped = _day(row.get("shipped_on", ""), "shipped_on")
            if shipped is None:
                raise ValueError("shipped_on is empty")
            last = _day(row.get("last_event_on", ""), "last_event_on")
            delivered = _day(row.get("delivered_on", ""), "delivered_on")
            promised_text = (row.get("promised_days") or "").strip()
            promised = int(promised_text) if promised_text else None
            if promised is not None and promised < 1:
                raise ValueError("promised_days must be 1 or more")
            status = (row.get("status") or "").strip()
            if shipped > as_of:
                raise ValueError("shipped_on is after the report date")
            if delivered is not None and delivered < shipped:
                raise ValueError("delivered_on is before shipped_on")
            if last is not None and last < shipped:
                raise ValueError("last_event_on is before shipped_on")
            if status == "Delivered" and delivered is None:
                raise ValueError("status is Delivered but delivered_on is empty")
            for name, value in (("order_ref", row.get("order_ref")), ("tracking", row.get("tracking")), ("carrier", row.get("carrier")), ("status", status)):
                if not (value or "").strip():
                    raise ValueError("%s is empty" % name)
            cost_text = (row.get("shipping_cost") or "").strip()
            currency = (row.get("currency") or "").strip().upper()
            cost = None
            if cost_text:
                if not currency:
                    raise ValueError("shipping_cost has no currency beside it")
                cost = money_minor(cost_text, currency)
            out.append(Shipment(row["order_ref"].strip(), row["tracking"].strip(), row["carrier"].strip(), status, shipped, last, delivered, promised,
                                cost, currency if cost is not None else None))
        except ValueError as exc:
            problems.append("row %d: %s" % (number, exc))
    if problems:
        raise ValueError("; ".join(problems))
    currencies = {s.currency for s in out if s.currency}
    if len(currencies) > 1:
        raise ValueError("the file prices shipping in more than one currency (%s); split it so no total adds two currencies" % ", ".join(sorted(currencies)))
    return out


def render(shipments: list[Shipment], as_of: date, params: Params = Params()) -> str:
    found = findings(shipments, as_of, params)
    lines = ["Shipments as of %s: %d in the file, %d open, %d to chase." % (as_of.isoformat(), len(shipments), sum(1 for s in shipments if is_open(s)), len(found)), ""]
    if found:
        lines.append("TO CHASE")
        for f in found:
            lines.append("  %-8s %-10s %-14s %-16s %s" % (f.kind, f.shipment.order_ref, f.shipment.carrier, f.shipment.tracking, f.reason))
    else:
        lines.append("TO CHASE: nothing")
    lines += ["", "CARRIERS (delivered shipments only; transit days are delivered minus shipped)"]
    stats = carrier_stats(shipments, as_of, params)
    for c in stats:
        if c.delivered:
            lines.append("  %-14s delivered %d, median %s days, 90th percentile %d days, %d%% after the promise, %d open past the promise" % (
                c.carrier, c.delivered, ("%g" % c.median_days), c.p90_days, round(100 * (c.late_share or 0)), c.open_past_promise))
        else:
            lines.append("  %-14s nothing delivered yet, %d open past the promise" % (c.carrier, c.open_past_promise))
    if any(c.costed for c in stats):
        lines += ["", "SHIPPING SPEND (every shipment that carries a cost, open ones included; average is per shipment)"]
        for c in stats:
            if c.costed:
                lines.append("  %-14s %d shipments, %s in all, %s each on average" % (c.carrier, c.costed, format_money(c.cost_total_minor, c.currency), format_money(c.cost_avg_minor, c.currency)))
            else:
                lines.append("  %-14s no cost recorded" % c.carrier)
    return "\n".join(lines) + "\n"
