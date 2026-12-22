"""The Jobber, ERPNext and NetSuite clients against the stand-ins in app/connectors/fsm_erp_fake.py, and the billing checks over what they read."""
from __future__ import annotations

import random
import sys
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.connectors.fake_http import Fault  # noqa: E402
from app.connectors.fsm_erp_fake import API_KEY, API_SECRET, NS_TOKEN, TOKEN, FakeERPNext, FakeJobber, FakeNetSuite  # noqa: E402
from app.orchestration.erpnext import ERPNextClient  # noqa: E402
from app.orchestration.errors import ApiError, AuthError, RateLimitedError  # noqa: E402
from app.orchestration.invoice_check import check_amounts, erpnext_unbilled_orders, jobber_invoice_findings, jobber_jobs_without_invoice, money  # noqa: E402
from app.orchestration.jobber import JobberClient  # noqa: E402
from app.orchestration.netsuite import NetSuiteClient, account_host  # noqa: E402
from scripts import billing_check  # noqa: E402

NOSLEEP = lambda s: None  # noqa: E731


def job(n: int, *, completed: bool, invoiced: bool) -> dict:
    return {"id": "j%d" % n, "jobNumber": n, "jobStatus": "requires_invoicing" if completed else "upcoming", "completedAt": "2026-12-01T10:00:00Z" if completed else None,
            "total": 100, "invoices": {"nodes": [{"id": "i%d" % n}] if invoiced else []}}


def invoice(n: int, total, deposit, paid, balance) -> dict:
    return {"id": "i%d" % n, "invoiceNumber": str(n), "invoiceStatus": "awaiting_payment",
            "amounts": {"total": total, "depositAmount": deposit, "paymentsTotal": paid, "invoiceBalance": balance}}


def test_jobber_reads_every_page_once_and_finds_the_completed_job_with_no_invoice():
    with FakeJobber(page_size=7) as server:
        server.rows["jobs"] = [job(n, completed=n % 2 == 0, invoiced=n != 4) for n in range(1, 31)]
        client = JobberClient(access_token=TOKEN, url=server.url + "/api/graphql", sleep=NOSLEEP)
        jobs = list(client.jobs())
        assert [j["jobNumber"] for j in jobs] == list(range(1, 31))
        assert [f.record for f in jobber_jobs_without_invoice(jobs)] == ["4"]
        assert server.requests[0].headers["x-jobber-graphql-version"]


def test_jobber_waits_out_a_throttled_answer_and_gives_up_when_it_never_clears():
    with FakeJobber() as server:
        server.rows["invoices"] = [invoice(1, 100, 0, 0, 100)]
        waits: list[float] = []
        client = JobberClient(access_token=TOKEN, url=server.url, sleep=waits.append, max_retries=2)
        server.throttle = 1
        assert len(list(client.invoices())) == 1 and waits == [1.0]
        server.throttle = 99
        with pytest.raises(RateLimitedError):
            list(client.invoices())


def test_jobber_refuses_a_wrong_token():
    with FakeJobber() as server:
        with pytest.raises(AuthError):
            list(JobberClient(access_token="wrong", url=server.url, sleep=NOSLEEP).jobs())


def test_the_five_thousand_dollar_estimate_with_a_change_order_left_off_is_reported_on_total_and_balance():
    findings = check_amounts("INV-1", estimate=5000, changes=[750], total=5000, deposit=2000, balance=3000)
    assert [(f.code, f.expected, f.actual) for f in findings] == [("total_differs_from_agreed_work", Decimal("5750.00"), Decimal("5000.00")),
                                                                ("balance_wrong", Decimal("3750.00"), Decimal("3000.00"))]
    assert check_amounts("INV-2", estimate=5000, changes=[750], total=5750, deposit=2000, balance=3750) == []


def test_jobber_invoice_balance_must_be_total_less_deposit_less_payments():
    good, bad = invoice(1, "100.10", "0.10", "50", "50.00"), invoice(2, 200, 50, 0, 200)
    assert [f.record for f in jobber_invoice_findings([good, bad])] == ["2"]


def test_money_reads_a_float_by_its_text_and_refuses_a_missing_amount():
    assert money(0.1) == Decimal("0.10")
    with pytest.raises(ValueError):
        money(None)


def test_erpnext_sends_the_token_header_pages_and_reads_only_submitted_documents():
    with FakeERPNext() as server:
        server.docs["Sales Order"] = [{"name": "SO-%03d" % i, "docstatus": 1, "status": "Completed", "per_billed": 100 if i != 3 else 40} for i in range(1, 12)]
        server.docs["Sales Order"].append({"name": "SO-999", "docstatus": 0, "status": "Completed", "per_billed": 0})
        client = ERPNextClient(base_url=server.url, api_key=API_KEY, api_secret=API_SECRET, sleep=NOSLEEP)
        orders = list(client.list("Sales Order", ["name", "status", "per_billed"], filters=[["docstatus", "=", 1]], page=4))
        assert [o["name"] for o in orders] == ["SO-%03d" % i for i in range(1, 12)]
        assert [f.record for f in erpnext_unbilled_orders(orders)] == ["SO-003"]
        assert server.requests[0].headers["authorization"] == "token %s:%s" % (API_KEY, API_SECRET)
        assert len(list(client.submitted_orders())) == 11
        with pytest.raises(AuthError):
            list(ERPNextClient(base_url=server.url, api_key=API_KEY, api_secret="no", sleep=NOSLEEP).submitted_invoices())


def test_netsuite_pages_by_offset_until_has_more_is_false():
    with FakeNetSuite(page_cap=3) as server:
        server.tables["CustInvc"] = [{"id": str(i), "total": "10", "balance": "0"} for i in range(8)]
        client = NetSuiteClient(account_id="123456_SB1", access_token=NS_TOKEN, base_url=server.url, sleep=NOSLEEP)
        assert [r["id"] for r in client.invoices()] == [str(i) for i in range(8)]
        assert [r.query["offset"] for r in server.requests] == ["0", "3", "6"]
        assert server.requests[0].headers["prefer"] == "transient"


def test_netsuite_retries_a_server_error_and_refuses_an_empty_page_that_claims_more():
    with FakeNetSuite() as server:
        server.tables["SalesOrd"] = [{"id": "1"}]
        client = NetSuiteClient(account_id="123", access_token=NS_TOKEN, base_url=server.url, sleep=NOSLEEP)
        server.faults.append(Fault(503, {}))
        assert len(list(client.sales_orders())) == 1
        server.faults.append(Fault(200, {"items": [], "hasMore": True}))
        with pytest.raises(ApiError):
            list(client.sales_orders())


def test_the_account_id_is_written_into_the_host_in_lower_case_with_a_hyphen():
    assert account_host("123456_SB1") == "123456-sb1.suitetalk.api.netsuite.com"
    with pytest.raises(ValueError):
        account_host("evil.com/x")


# ----------------------------------------------------------------------------- the command and random worlds

def test_billing_check_reads_each_source_and_reports():
    with FakeJobber() as j, FakeERPNext() as e, FakeNetSuite() as n:
        j.rows["jobs"] = [job(1, completed=True, invoiced=False)]
        e.docs["Sales Invoice"] = [{"name": "INV-1", "docstatus": 1, "grand_total": 100, "outstanding_amount": 90, "total_advance": 40}]
        n.tables["CustInvc"] = [{"id": "1", "tranid": "INV9", "total": "10", "balance": "12"}]
        assert [f.code for f in billing_check.run("jobber", {"JOBBER_ACCESS_TOKEN": TOKEN, "JOBBER_URL": j.url})] == ["completed_job_not_invoiced"]
        env = {"ERPNEXT_URL": e.url, "ERPNEXT_API_KEY": API_KEY, "ERPNEXT_API_SECRET": API_SECRET}
        assert [(f.code, f.record) for f in billing_check.run("erpnext", env)] == [("balance_wrong", "INV-1")]
        env = {"NETSUITE_ACCOUNT_ID": "1", "NETSUITE_ACCESS_TOKEN": NS_TOKEN, "NETSUITE_URL": n.url}
        assert [f.record for f in billing_check.run("netsuite", env)] == ["INV9"]


@pytest.mark.parametrize("seed", range(15))
def test_random_worlds_read_every_record_once_and_flag_exactly_the_broken_ones(seed):
    """Page size, record count, throttling and which records are broken vary together."""
    rng = random.Random(seed)
    with FakeJobber(page_size=rng.randint(1, 9)) as server:
        unbilled, wrong = [], []
        for n in range(rng.randint(1, 40)):
            completed, invoiced = rng.random() < 0.6, rng.random() < 0.7
            server.rows["jobs"].append(job(n, completed=completed, invoiced=invoiced))
            if completed and not invoiced:
                unbilled.append(str(n))
            total, deposit, paid = rng.randint(200, 100000), rng.randint(0, 50), rng.randint(0, 50)
            off = rng.choice([0, 0, 0, 1, -1, 100])
            server.rows["invoices"].append(invoice(n, "%.2f" % (total / 100), "%.2f" % (deposit / 100), "%.2f" % (paid / 100), "%.2f" % ((total - deposit - paid + off) / 100)))
            if off:
                wrong.append(str(n))
        client = JobberClient(access_token=TOKEN, url=server.url, sleep=NOSLEEP)
        server.throttle = rng.randint(0, 3)
        assert [f.record for f in jobber_jobs_without_invoice(client.jobs())] == unbilled
        server.throttle = rng.randint(0, 3)
        assert [f.record for f in jobber_invoice_findings(client.invoices())] == wrong
