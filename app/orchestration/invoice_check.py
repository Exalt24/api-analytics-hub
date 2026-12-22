"""The two checks a tester runs when billing looks wrong, over records read from Jobber, ERPNext or NetSuite.

  * A completed job with no invoice.
  * An invoice whose balance is not total minus deposit minus payments, or whose total is not the approved estimate plus the approved change orders.
Money is compared as Decimal to the cent. A float is read through its text, so 0.1 stays 0.1.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Iterable

CENT = Decimal("0.01")


def _label(row: dict[str, Any], key: str) -> str:
    """The record number when there is one (0 is a number), else the id."""
    return str(row["id"] if row.get(key) in (None, "") else row[key])


def money(value: Any) -> Decimal:
    if value is None or isinstance(value, bool):
        raise ValueError("an amount is missing")
    return Decimal(str(value)).quantize(CENT)


@dataclass(frozen=True)
class Finding:
    code: str
    record: str
    expected: Decimal | None = None
    actual: Decimal | None = None


def check_amounts(record: str, *, total: Any, balance: Any, deposit: Any = 0, payments: Any = 0, estimate: Any = None, changes: Iterable[Any] = ()) -> list[Finding]:
    out: list[Finding] = []
    if estimate is not None:
        agreed = money(estimate) + sum((money(c) for c in changes), Decimal(0))
        if money(total) != agreed:
            out.append(Finding("total_differs_from_agreed_work", record, agreed, money(total)))
        base = agreed
    else:
        base = money(total)
    owed = base - money(deposit) - money(payments)
    if money(balance) != owed:
        out.append(Finding("balance_wrong", record, owed, money(balance)))
    return out


def jobber_jobs_without_invoice(jobs: Iterable[dict[str, Any]]) -> list[Finding]:
    """A job with a completion time and no invoice attached."""
    return [Finding("completed_job_not_invoiced", _label(j, "jobNumber"))
            for j in jobs if j.get("completedAt") and not (j.get("invoices") or {}).get("nodes")]


def jobber_invoice_findings(invoices: Iterable[dict[str, Any]]) -> list[Finding]:
    out: list[Finding] = []
    for inv in invoices:
        a = inv["amounts"]
        out += check_amounts(_label(inv, "invoiceNumber"), total=a["total"], balance=a["invoiceBalance"],
                             deposit=a.get("depositAmount") or 0, payments=a.get("paymentsTotal") or 0)
    return out


def erpnext_unbilled_orders(orders: Iterable[dict[str, Any]]) -> list[Finding]:
    """A completed Sales Order that is not fully billed (`per_billed` under 100)."""
    return [Finding("completed_order_not_fully_billed", o["name"], Decimal(100), money(o.get("per_billed") or 0))
            for o in orders if o.get("status") in ("Completed", "To Bill") and money(o.get("per_billed") or 0) < 100]
