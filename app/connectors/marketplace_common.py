"""What the Shopee, Lazada and TikTok Shop connectors share: the day tally and the time pieces.

THE TALLY. Each marketplace names an order, a status and an amount differently (docs/MARKETPLACE_FIELD_MAPPING.md), so each connector first
translates one order into the same few facts and hands them to `Tally.add`: the UTC day it was created, whether it counts as an order,
whether it is a cancelled order, its units, its gross money and the money of what was returned. The tally owns the rest: one currency per
window, whole-window zero rows, and the canonical points.

The six daily figures a marketplace connector can write (migration 031 adds the two that did not exist):
  orders            orders created that day that were paid or payable: not unpaid and not cancelled
  cancelled_orders  orders created that day that ended cancelled
  units_sold        units on the counted orders
  gross_sales       what the buyers paid for the counted orders (money, the order's own currency)
  refunds           the value of items already returned on the counted orders (money; only where the order answer carries it)
  net_sales         gross_sales minus refunds (written with refunds)

A day with no order is written as zeros, because the query was answered for the whole window. With no priced order in the window there is
no currency to put beside a zero, and money without one is refused, so such a window writes the three counts only.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Mapping

from .base import CanonicalPoint, UpstreamBroken

COUNT_METRICS = ("orders", "cancelled_orders", "units_sold")


def utc_midnight(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=timezone.utc)


def epoch(moment: datetime) -> int:
    return int(moment.timestamp())


def window_bounds(window_start: date, window_end: date) -> tuple[datetime, datetime]:
    if window_end <= window_start:
        raise ValueError("the window must hold at least one day")
    return utc_midnight(window_start), utc_midnight(window_end)


def chunks(start: datetime, end: datetime, days: int):
    """[start, end) cut into half open pieces of at most `days` days."""
    cursor = start
    while cursor < end:
        nxt = min(end, cursor + timedelta(days=days))
        yield cursor, nxt
        cursor = nxt


@dataclass
class Tally:
    window_start: date
    window_end: date
    with_refunds: bool
    _days: dict[date, list[int]] = field(default_factory=dict)       # [orders, cancelled, units, gross, refunds]
    currencies: set[str] = field(default_factory=set)

    def note_currency(self, currency: str | None) -> None:
        if currency:
            self.currencies.add(currency)
            if len(self.currencies) > 1:
                raise UpstreamBroken("orders name two currencies: %s" % ", ".join(sorted(self.currencies)))

    def add(self, day: date, *, counted: bool, cancelled: bool, units: int = 0, gross: int = 0, refunds: int = 0, currency: str | None = None) -> None:
        self.note_currency(currency)
        row = self._days.setdefault(day, [0, 0, 0, 0, 0])
        if cancelled:
            row[1] += 1
        elif counted:
            row[0] += 1
            row[2] += units
            row[3] += gross
            row[4] += refunds

    def points(self, raw: Mapping[str, Any]) -> list[CanonicalPoint]:
        currency = next(iter(self.currencies), None)
        out: list[CanonicalPoint] = []
        day = self.window_start
        while day < self.window_end:
            orders, cancelled, units, gross, refunds = self._days.get(day, [0, 0, 0, 0, 0])
            out.append(CanonicalPoint("orders", day, orders, None, raw))
            out.append(CanonicalPoint("cancelled_orders", day, cancelled, None, raw))
            out.append(CanonicalPoint("units_sold", day, units, None, raw))
            if currency is not None:
                out.append(CanonicalPoint("gross_sales", day, gross, currency, raw))
                if self.with_refunds:
                    out.append(CanonicalPoint("refunds", day, refunds, currency, raw))
                    out.append(CanonicalPoint("net_sales", day, gross - refunds, currency, raw))
            day += timedelta(days=1)
        return out
