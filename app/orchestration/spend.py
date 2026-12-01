"""A spend anomaly detector over an Azure Cost Management export, and a throttle decision for an agent budget.

READS a cost details CSV with the column names of Microsoft's saved cost details page (docs/vendor-contract/azure-devops/azure-cost-details-fields.txt): the date is `Date` (or the older
`UsageDateTime`), the cost `CostInBillingCurrency` (or the older `Cost` and `PreTaxCost`), the currency `BillingCurrency` (or `BillingCurrencyCode`), the group `ServiceName`, `MeterCategory`
or `ResourceGroup`. A date is `yyyy-mm-dd` or `mm/dd/yyyy` (the saved page shows both families). Money is an integer of minor units (cents), rounded half up, like every amount in this hub.
A file with two currencies is refused: adding euros to dollars would make an anomaly out of nothing.

DETECTS per day: the baseline is the MEDIAN of the previous `window` calendar days (a day with no row is a day of zero spend, not a gap), and a day is flagged when its cost is at least
`ratio` times the baseline AND exceeds it by at least `floor` minor units. The median is used because a mean follows a spike; the floor keeps a 3 cent day from being a "3x spike".
With fewer than `min_history` days before it, a day is never flagged (no baseline yet).

DECIDES `allow`, `cap` or `pause` for the latest day against an `AgentBudget`: past the monthly cap is `pause`; a day at `pause_ratio` times its baseline is `pause`; any other flagged day,
or a month that projects past the cap, is `cap` with a daily cap in minor units; otherwise `allow`. It is the policy only: nothing here calls an agent, and no Azure subscription was used
(the export is generated, see docs/orchestration.md).
"""
from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Iterable

DATE_COLUMNS = ("date", "usagedatetime", "usagedate")
COST_COLUMNS = ("costinbillingcurrency", "cost", "pretaxcost")
CURRENCY_COLUMNS = ("billingcurrency", "billingcurrencycode", "currency")
GROUP_COLUMNS = ("servicename", "metercategory", "resourcegroup")


class ExportError(ValueError):
    """The file is not a cost export this reader understands."""


def parse_date(text: str) -> date:
    text = text.strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%SZ"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise ExportError("not a date: %r" % text[:30])


def minor_units(text: str) -> int:
    try:
        amount = Decimal(text.strip())
    except InvalidOperation:
        raise ExportError("not an amount: %r" % text[:30]) from None
    if not amount.is_finite():
        raise ExportError("not a finite amount: %r" % text[:30])
    return int((amount * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


@dataclass
class Export:
    currency: str
    daily: dict[date, int]
    by_group: dict[str, dict[date, int]] = field(default_factory=dict)
    rows: int = 0


def _pick(header: list[str], names: tuple[str, ...]) -> str | None:
    lowered = {h.strip().lower(): h for h in header}
    for name in names:
        if name in lowered:
            return lowered[name]
    return None


def read_export(text: str) -> Export:
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    header = reader.fieldnames or []
    date_col, cost_col = _pick(header, DATE_COLUMNS), _pick(header, COST_COLUMNS)
    if not date_col or not cost_col:
        raise ExportError("the file has no date column (%s) or no cost column (%s)" % ("/".join(DATE_COLUMNS), "/".join(COST_COLUMNS)))
    cur_col, group_col = _pick(header, CURRENCY_COLUMNS), _pick(header, GROUP_COLUMNS)
    daily: dict[date, int] = {}
    groups: dict[str, dict[date, int]] = {}
    currencies: set[str] = set()
    rows = 0
    for row in reader:
        if not any((v or "").strip() for v in row.values()):
            continue
        day = parse_date(row[date_col] or "")
        cost = minor_units(row[cost_col] or "")
        if cur_col and (row.get(cur_col) or "").strip():
            currencies.add(row[cur_col].strip().upper())
        daily[day] = daily.get(day, 0) + cost
        if group_col:
            g = (row.get(group_col) or "").strip() or "(none)"
            groups.setdefault(g, {})
            groups[g][day] = groups[g].get(day, 0) + cost
        rows += 1
    if not daily:
        raise ExportError("the file has no rows")
    if len(currencies) > 1:
        raise ExportError("the file mixes currencies (%s)" % ", ".join(sorted(currencies)))
    return Export(next(iter(currencies), "USD"), daily, groups, rows)


def median_int(values: list[int]) -> int:
    """The median of whole minor units: the middle one, or for an even count the floor of the mean of the two middle ones."""
    ordered = sorted(values)
    mid = len(ordered) // 2
    return ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) // 2


def fill_days(daily: dict[date, int], start: date | None = None, end: date | None = None) -> list[tuple[date, int]]:
    first, last = start or min(daily), end or max(daily)
    return [(first + timedelta(days=i), daily.get(first + timedelta(days=i), 0)) for i in range((last - first).days + 1)]


@dataclass(frozen=True)
class Flag:
    day: date
    cost: int
    baseline: int
    ratio: float


def detect(daily: dict[date, int], *, window: int = 7, ratio: float = 2.0, floor: int = 500, min_history: int = 5) -> list[Flag]:
    """Flag days far above the median of the days before them. `floor` and every cost are in minor units."""
    if window < 1 or ratio <= 1 or min_history < 1:
        raise ValueError("window and min_history need at least 1 and ratio must be above 1")
    series = fill_days(daily)
    flags: list[Flag] = []
    for i, (day, cost) in enumerate(series):
        history = [c for _, c in series[max(0, i - window):i]]
        if len(history) < min_history:
            continue
        baseline = median_int(history)
        if cost >= baseline * ratio and cost - baseline >= floor and cost > baseline:
            flags.append(Flag(day, cost, baseline, (cost / baseline) if baseline else float("inf")))
    return flags


@dataclass(frozen=True)
class AgentBudget:
    monthly_cap: int  # minor units
    pause_ratio: float = 5.0
    cap_ratio: float = 1.5  # the daily cap when throttled, as a multiple of the baseline


@dataclass(frozen=True)
class Decision:
    action: str  # allow | cap | pause
    daily_cap: int | None
    reasons: tuple[str, ...]
    day: date
    month_to_date: int


def decide(daily: dict[date, int], budget: AgentBudget, *, window: int = 7, ratio: float = 2.0, floor: int = 500, min_history: int = 5) -> Decision:
    series = fill_days(daily)
    today = series[-1][0]
    mtd = sum(c for d, c in series if (d.year, d.month) == (today.year, today.month))
    reasons: list[str] = []
    if mtd >= budget.monthly_cap:
        return Decision("pause", 0, ("month to date %d is at or past the monthly cap %d" % (mtd, budget.monthly_cap),), today, mtd)
    flags = [f for f in detect(daily, window=window, ratio=ratio, floor=floor, min_history=min_history) if f.day == today]
    action, daily_cap = "allow", None
    if flags:
        flag = flags[0]
        if flag.baseline > 0 and flag.ratio >= budget.pause_ratio:
            return Decision("pause", 0, ("day cost %d is %.1f times its baseline %d" % (flag.cost, flag.ratio, flag.baseline),), today, mtd)
        action = "cap"
        daily_cap = max(int(flag.baseline * budget.cap_ratio), floor)
        reasons.append("day cost %d is %s its baseline %d" % (flag.cost, "%.1f times" % flag.ratio if flag.baseline else "far above", flag.baseline))
    days_left = (date(today.year + (today.month == 12), today.month % 12 + 1, 1) - today).days - 1
    elapsed = today.day
    projected = mtd + int(mtd / elapsed * days_left) if elapsed else mtd
    if projected > budget.monthly_cap:
        remaining = budget.monthly_cap - mtd
        allowed = max(remaining // days_left, 0) if days_left else remaining
        action = "cap"
        daily_cap = allowed if daily_cap is None else min(daily_cap, allowed)
        reasons.append("the month projects to %d against a cap of %d" % (projected, budget.monthly_cap))
    return Decision(action, daily_cap, tuple(reasons), today, mtd)


def worst_groups(export: Export, flags_day: date, *, window: int = 7, ratio: float = 2.0, floor: int = 500) -> list[tuple[str, Flag]]:
    """Which services or resource groups the flagged day came from, largest first: the same detector run per group."""
    out: list[tuple[str, Flag]] = []
    for name, series in export.by_group.items():
        for flag in detect(series, window=window, ratio=ratio, floor=floor):
            if flag.day == flags_day:
                out.append((name, flag))
    return sorted(out, key=lambda item: item[1].cost - item[1].baseline, reverse=True)


def decision_exit_code(decision: Decision) -> int:
    return {"allow": 0, "cap": 10, "pause": 20}[decision.action]


def lines(flags: Iterable[Flag]) -> list[str]:
    return ["%s cost %d baseline %d (%.1fx)" % (f.day.isoformat(), f.cost, f.baseline, f.ratio) for f in flags]
