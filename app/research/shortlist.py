"""Turn a sheet of candidate products into a shortlist with the numbers behind each pick.

For an Australian store whose prices include GST. Per unit: the GST inside the sale price goes to the tax office,
the card fee comes off the price, and supplier price plus shipping is the cost (less its GST when the store is registered).
What is left is the most that can be spent on advertising to sell one unit before the sale loses money.
Fee and tax figures are parameters: check them against the store's own plan before trusting a margin.
"""
from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

CENT = Decimal("0.01")
REQUIRED = ("product", "supplier", "supplier_price", "shipping", "sell_price")


@dataclass(frozen=True)
class Terms:
    gst_registered: bool = True
    card_rate: Decimal = Decimal("0.0175")
    card_fixed: Decimal = Decimal("0.30")
    min_margin: Decimal = Decimal("0.30")  # share of the price excluding GST


@dataclass(frozen=True)
class Result:
    product: str
    supplier: str
    sell_price: Decimal
    landed_cost: Decimal
    margin: Decimal
    margin_share: Decimal
    competitor_low: Decimal | None
    demand_note: str
    problems: tuple[str, ...]

    @property
    def keep(self) -> bool:
        return not self.problems


def _money(row: dict, key: str, number: int) -> Decimal:
    raw = (row.get(key) or "").strip().lstrip("$").replace(",", "")
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise ValueError(f"row {number}: {key} is not an amount: {raw!r}") from None
    if not value.is_finite() or value < 0:
        raise ValueError(f"row {number}: {key} must be zero or more, got {raw!r}")
    return value


def assess(row: dict, number: int, terms: Terms = Terms()) -> Result:
    for key in REQUIRED:
        if not (row.get(key) or "").strip():
            raise ValueError(f"row {number}: {key} is empty")
    price = _money(row, "sell_price", number)
    if price == 0:
        raise ValueError(f"row {number}: sell_price must be above zero")
    cost = _money(row, "supplier_price", number) + _money(row, "shipping", number)
    gst = price / 11 if terms.gst_registered else Decimal(0)
    net_cost = cost - (cost / 11 if terms.gst_registered else Decimal(0))
    fee = price * terms.card_rate + terms.card_fixed
    margin = price - gst - fee - net_cost
    share = margin / (price - gst)
    low = _money(row, "competitor_low", number) if (row.get("competitor_low") or "").strip() else None
    note = (row.get("demand_note") or "").strip()
    problems = []
    if margin <= 0:
        problems.append("loses money before any advertising")
    elif share < terms.min_margin:
        problems.append(f"margin under {terms.min_margin:.0%}")
    if low is None:
        problems.append("no competitor price checked")
    elif price > low * Decimal("1.15"):
        problems.append("priced more than 15% above the cheapest competitor")
    if not note:
        problems.append("no demand evidence written down")
    return Result(row["product"].strip(), row["supplier"].strip(), price, cost.quantize(CENT, ROUND_HALF_UP),
                  margin.quantize(CENT, ROUND_HALF_UP), share, low, note, tuple(problems))


def shortlist(text: str, terms: Terms = Terms()) -> list[Result]:
    """Every candidate, the ones worth listing first, each group ordered by margin per unit."""
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    missing = [c for c in REQUIRED if c not in (reader.fieldnames or [])]
    if missing:
        raise ValueError("the sheet has no column: " + ", ".join(missing))
    results = [assess(row, n, terms) for n, row in enumerate(reader, start=2) if any(str(v or "").strip() for v in row.values())]  # cleared cells leave a row of commas
    return sorted(results, key=lambda r: (not r.keep, -r.margin, r.product.lower()))


def render(results: list[Result]) -> str:
    kept = [r for r in results if r.keep]
    out = [f"# Product shortlist: {len(kept)} of {len(results)} candidates", "",
           "| Product | Supplier | Sell | Landed cost | Margin per unit (most to spend on ads) | Margin | Cheapest competitor | Demand evidence |",
           "|---|---|---|---|---|---|---|---|"]
    for r in kept:
        out.append(f"| {r.product} | {r.supplier} | ${r.sell_price} | ${r.landed_cost} | ${r.margin} | {r.margin_share:.0%} | ${r.competitor_low} | {r.demand_note} |")
    left = [r for r in results if not r.keep]
    if left:
        out += ["", "## Left out", ""]
        out += [f"- {r.product} ({r.supplier}), margin ${r.margin}: {'; '.join(r.problems)}" for r in left]
    return "\n".join(out) + "\n"
