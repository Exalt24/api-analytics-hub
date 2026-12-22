"""Reads billing records from Jobber, ERPNext or NetSuite and prints what a tester should look at.

    python scripts/billing_check.py jobber     # JOBBER_ACCESS_TOKEN (JOBBER_URL for a stand-in)
    python scripts/billing_check.py erpnext    # ERPNEXT_URL, ERPNEXT_API_KEY, ERPNEXT_API_SECRET
    python scripts/billing_check.py netsuite   # NETSUITE_ACCOUNT_ID, NETSUITE_ACCESS_TOKEN (NETSUITE_URL for a stand-in)

Exit 0 when nothing is found, 1 when there are findings.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.orchestration.erpnext import ERPNextClient  # noqa: E402
from app.orchestration.invoice_check import Finding, check_amounts, erpnext_unbilled_orders, jobber_invoice_findings, jobber_jobs_without_invoice, money  # noqa: E402
from app.orchestration.jobber import DEFAULT_URL, JobberClient  # noqa: E402
from app.orchestration.netsuite import NetSuiteClient  # noqa: E402


def run(source: str, env: dict[str, str]) -> list[Finding]:
    if source == "jobber":
        client = JobberClient(access_token=env["JOBBER_ACCESS_TOKEN"], url=env.get("JOBBER_URL") or DEFAULT_URL)
        return jobber_jobs_without_invoice(client.jobs()) + jobber_invoice_findings(client.invoices())
    if source == "erpnext":
        erp = ERPNextClient(base_url=env["ERPNEXT_URL"], api_key=env["ERPNEXT_API_KEY"], api_secret=env["ERPNEXT_API_SECRET"])
        out = erpnext_unbilled_orders(erp.submitted_orders())
        for inv in erp.submitted_invoices():
            paid = money(inv["grand_total"]) - money(inv["outstanding_amount"])
            if paid < money(inv.get("total_advance") or 0):
                out += check_amounts(inv["name"], total=inv["grand_total"], deposit=inv["total_advance"], balance=inv["outstanding_amount"])
        return out
    if source == "netsuite":
        ns = NetSuiteClient(account_id=env["NETSUITE_ACCOUNT_ID"], access_token=env["NETSUITE_ACCESS_TOKEN"], base_url=env.get("NETSUITE_URL"))
        return [Finding("balance_over_total", str(r.get("tranid") or r["id"]), money(r["total"]), money(r["balance"]))
                for r in ns.invoices() if money(r["balance"]) > money(r["total"]) or money(r["balance"]) < 0]
    raise ValueError("the source is jobber, erpnext or netsuite")


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 2
    findings = run(argv[1], dict(os.environ))
    for f in findings:
        print(f.code, f.record, "" if f.expected is None else "expected %s got %s" % (f.expected, f.actual))
    print("%d finding(s)" % len(findings))
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
