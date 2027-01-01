"""The Xero connector and its bank reconciliation check against the stand-in server, over real HTTP on 127.0.0.1.

They prove the requests the connector builds, how it reads the documented response shapes, the money, date and flag rules, the paging, the error
taxonomy and what the reconciliation check reports. They do not prove Xero accepts a request: the server is written from Xero's public pages and no
Xero organisation was called.
"""
from __future__ import annotations

import random
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.connectors.base import AuthExpired, AuthRevoked, RateLimited, UpstreamBroken  # noqa: E402
from app.connectors.fake_http import Fault  # noqa: E402
from app.connectors.xero import XeroConnector  # noqa: E402
from app.connectors.xero_fake import FakeXero  # noqa: E402
from vendor_helpers import Sleeps, client, collect, points_of, retrier, run  # noqa: E402

TOKEN = "eyJ-SECRET-xero-token"
START, END = date(2026, 10, 1), date(2026, 11, 1)


@pytest.fixture()
def server():
    with FakeXero(token=TOKEN) as fake:
        yield fake


def make(server, sleeps=None, **kw):
    kw.setdefault("access_token", TOKEN)
    kw.setdefault("tenant_id", server.tenant)
    return XeroConnector(base_url=server.url, client=client(), retrier=retrier(sleeps), **kw)


def by_key(server, start=START, end=date(2026, 10, 4), **kw):
    pages = run(collect(make(server, **kw), start, end))
    return {(p.metric_key, p.observed_on.day): p.value_numeric for p in points_of(pages)}


def check(server, **kw):
    return run(make(server, **kw).reconcile(window_start=START, window_end=END))


# ---------------------------------------------------------------- daily invoice figures


def test_approved_and_paid_sales_invoices_are_counted_per_day_in_exact_minor_units(server):
    server.add_invoice("2026-10-01", "2025.00", due="1025.00")
    server.add_invoice("2026-10-01", "0.10", due="0", status="PAID")
    server.add_invoice("2026-10-03", "32.06")
    got = by_key(server)
    assert (got[("invoices", 1)], got[("invoiced_amount", 1)], got[("invoice_open_balance", 1)]) == (2, 202510, 102500)
    assert (got[("invoices", 2)], got[("invoiced_amount", 2)]) == (0, 0)
    assert got[("invoiced_amount", 3)] == 3206


def test_drafts_voids_deleted_bills_and_days_outside_the_window_are_not_counted(server):
    server.add_invoice("2026-10-01", "10.00")
    for status in ("DRAFT", "SUBMITTED", "VOIDED", "DELETED"):
        server.add_invoice("2026-10-01", "99.00", status=status)
    server.add_invoice("2026-10-01", "77.00", kind="ACCPAY")
    server.add_invoice("2026-09-30", "55.00")
    server.add_invoice("2026-10-04", "55.00")
    got = by_key(server)
    assert (got[("invoices", 1)], got[("invoiced_amount", 1)]) == (1, 1000)


def test_the_invoice_request_is_the_documented_one(server):
    by_key(server)
    seen = server.requests[-1]
    assert seen.method == "GET" and seen.path == "/api.xro/2.0/Invoices"
    assert seen.headers["authorization"] == "Bearer " + TOKEN and seen.headers["xero-tenant-id"] == server.tenant
    assert seen.headers["accept"] == "application/json"
    assert seen.query["where"] == 'Type=="ACCREC" AND Date>=DateTime(2026, 10, 1) AND Date<DateTime(2026, 10, 4)'
    assert seen.query["Statuses"] == "AUTHORISED,PAID" and seen.query["order"] == "Date"
    assert seen.query["page"] == "1" and seen.query["pageSize"] == "1000"


def test_every_page_is_read(server):
    server.max_page_size = 2
    for _ in range(5):
        server.add_invoice("2026-10-02", "1.00")
    assert by_key(server)[("invoiced_amount", 2)] == 500
    assert [r.query["page"] for r in server.requests] == ["1", "2", "3"]


def test_a_row_that_appears_twice_refuses_the_whole_read(server):
    row = server.add_invoice("2026-10-02", "1.00")
    server.records["Invoices"].append((date(2026, 10, 2), row))
    with pytest.raises(UpstreamBroken, match="appears twice"):
        by_key(server)


def test_two_currencies_are_kept_apart_rather_than_added(server):
    server.add_invoice("2026-10-01", "1.00")
    server.add_invoice("2026-10-01", "2.00", currency="AUD")
    pages = run(collect(make(server), START, date(2026, 10, 2)))
    assert {p.currency: p.value_numeric for p in points_of(pages) if p.metric_key == "invoiced_amount"} == {"NZD": 100, "AUD": 200}


@pytest.mark.parametrize("patch, message", [
    ({"DateString": "2027-01-01T00:00:00"}, "outside the window"),
    ({"Status": "DRAFT"}, "filter was not applied"),
])
def test_a_server_that_ignores_the_filter_is_noticed(server, patch, message):
    row = server.add_invoice("2026-10-01", "1.00")
    body = {"pagination": {"pageCount": 1}, "Invoices": [{**row, "Total": "1.00", "AmountDue": "1.00", **patch}]}
    server.faults.append(Fault(200, body))
    with pytest.raises(UpstreamBroken, match=message):
        by_key(server)


def test_a_list_without_its_page_count_is_refused_not_read_as_one_page(server):
    server.faults.append(Fault(200, {"Invoices": []}))
    with pytest.raises(UpstreamBroken, match="pageCount"):
        by_key(server)


# ---------------------------------------------------------------- the reconciliation check


def test_unreconciled_money_is_listed_per_account_from_both_bank_transactions_and_payments(server):
    bank = server.add_account("Business Bank Account")
    card = server.add_account("Company Credit Card", code="800", kind="CREDITCARD")
    server.add_bank_transaction(bank, "2026-10-02", "49.90", reference="fee")
    server.add_bank_transaction(bank, "2026-10-03", "10.00", reconciled=True)
    server.add_payment(bank, "2026-10-05", "500.00", reference="INV-0001")
    server.add_payment(bank, "2026-10-06", "120.00", kind="ACCPAYPAYMENT", reconciled=True)
    server.add_bank_transaction(card, "2026-10-04", "89.00", attached=False)
    got = check(server)
    assert [a.name for a in got] == ["Business Bank Account", "Company Credit Card"]
    b, c = got
    assert [(i.source, i.direction, i.amount_minor, i.reference) for i in b.unreconciled] == [
        ("bank transaction", "out", 4990, "fee"), ("payment", "in", 50000, "INV-0001")]
    assert (b.reconciled, b.total_minor("in"), b.total_minor("out"), b.clean) == (2, 50000, 4990, False)
    assert (c.kind, c.total_minor("out"), c.unreconciled[0].missing_document) == ("CREDITCARD", 8900, True)
    assert b.unreconciled[0].missing_document is False and b.unreconciled[1].missing_document is False


def test_an_account_with_everything_reconciled_is_clean(server):
    bank = server.add_account("Business Bank Account")
    server.add_bank_transaction(bank, "2026-10-02", "1.00", reconciled="true")
    server.add_payment(bank, "2026-10-02", "1.00", reconciled=True)
    (account,) = check(server)
    assert account.clean and account.reconciled == 2


def test_the_string_false_is_read_as_not_reconciled(server):
    bank = server.add_account("Bank")
    server.add_bank_transaction(bank, "2026-10-02", "1.00", reconciled="false", attached="false")
    (account,) = check(server)
    assert [i.missing_document for i in account.unreconciled] == [True]


@pytest.mark.parametrize("value", [None, "yes", 1, 0])
def test_a_flag_that_is_neither_true_nor_false_is_refused(server, value):
    bank = server.add_account("Bank")
    server.add_bank_transaction(bank, "2026-10-02", "1.00", reconciled=value)
    with pytest.raises(UpstreamBroken, match="IsReconciled"):
        check(server)


@pytest.mark.parametrize("kind, direction", [
    ("ACCRECPAYMENT", "in"), ("ACCPAYPAYMENT", "out"), ("ARCREDITPAYMENT", "out"), ("APCREDITPAYMENT", "in"),
    ("AROVERPAYMENTPAYMENT", "out"), ("ARPREPAYMENTPAYMENT", "out"), ("APPREPAYMENTPAYMENT", "in"), ("APOVERPAYMENTPAYMENT", "in"),
])
def test_each_payment_type_moves_money_the_right_way(server, kind, direction):
    bank = server.add_account("Bank")
    server.add_payment(bank, "2026-10-02", "1.00", kind=kind)
    assert check(server)[0].unreconciled[0].direction == direction


def test_money_received_is_in_and_an_overpayment_spend_is_out(server):
    bank = server.add_account("Bank")
    server.add_bank_transaction(bank, "2026-10-02", "1.00", kind="RECEIVE")
    server.add_bank_transaction(bank, "2026-10-03", "2.00", kind="SPEND-OVERPAYMENT")
    assert [i.direction for i in check(server)[0].unreconciled] == ["in", "out"]


def test_deleted_items_are_left_out_and_so_are_payments_on_a_non_bank_account(server):
    bank = server.add_account("Bank")
    server.add_bank_transaction(bank, "2026-10-02", "1.00", status="DELETED")
    server.add_payment(bank, "2026-10-02", "1.00", status="DELETED")
    server.add_payment("an-owner-funds-account", "2026-10-02", "1.00")
    (account,) = check(server)
    assert account.clean and account.reconciled == 0


def test_a_bank_transaction_on_an_unlisted_account_is_refused_not_dropped(server):
    server.add_account("Bank")
    server.add_bank_transaction("someone-else", "2026-10-02", "1.00")
    with pytest.raises(UpstreamBroken, match="does not hold"):
        check(server)


def test_a_payment_is_counted_in_the_account_currency_not_the_invoice_currency(server):
    bank = server.add_account("Bank")
    server.add_payment(bank, "2026-10-02", "165.00", invoice_amount="100.00")
    assert check(server)[0].unreconciled[0].amount_minor == 16500


def test_an_item_dated_outside_the_window_is_refused(server):
    bank = server.add_account("Bank")
    row = server.add_bank_transaction(bank, "2026-10-02", "1.00")
    row["DateString"] = "2026-12-01T00:00:00"
    with pytest.raises(UpstreamBroken, match="outside the window"):
        check(server)


def test_the_bank_account_number_is_not_kept(server):
    server.add_account("Bank")
    assert "0209087654321050" not in repr(check(server))


# ---------------------------------------------------------------- errors and limits


def test_verify_names_the_organisation(server):
    assert run(make(server).verify()) == "Xero organisation Demo Company (NZ) (%s)" % server.tenant


def test_a_bad_token_and_a_foreign_organisation_are_told_apart(server):
    with pytest.raises(AuthExpired) as bad:
        run(make(server, access_token="wrong-SECRET").verify())
    assert "SECRET" not in str(bad.value)
    with pytest.raises(AuthRevoked):
        run(make(server, tenant_id="00000000-0000-0000-0000-000000000000").verify())


def test_a_short_wait_is_slept_and_retried(server):
    server.faults.append(Fault(429, {}, {"Retry-After": "2", "X-Rate-Limit-Problem": "minute"}))
    sleeps = Sleeps()
    assert run(make(server, sleeps).verify()).startswith("Xero organisation")
    assert len(server.requests) == 2 and sleeps.calls == [2.0]


def test_the_daily_limit_is_handed_to_the_caller_not_slept(server):
    server.faults.append(Fault(429, {}, {"Retry-After": "3600", "X-Rate-Limit-Problem": "day"}))
    sleeps = Sleeps()
    with pytest.raises(RateLimited, match="day limit") as err:
        run(make(server, sleeps).verify())
    assert err.value.retry_after_seconds == 3600 and not sleeps.calls


def test_an_outage_is_retried_and_a_bad_request_is_not(server):
    server.faults.append(Fault(503, {}))
    run(make(server, Sleeps()).verify())
    assert len(server.requests) == 2
    server.faults.append(Fault(400, {"Message": "bad"}))
    with pytest.raises(UpstreamBroken, match="HTTP 400"):
        run(make(server).verify())
    assert len(server.requests) == 3


def test_the_environment_builds_a_connector_and_names_what_is_missing():
    with pytest.raises(ValueError, match="XERO_TENANT_ID and XERO_ACCESS_TOKEN"):
        XeroConnector.from_env({})
    built = XeroConnector.from_env({"XERO_TENANT_ID": "45e4708e-d862-4111-ab3a-dd8cd03913e1", "XERO_ACCESS_TOKEN": TOKEN})
    assert TOKEN not in repr(built)
    run(built.aclose())


# ---------------------------------------------------------------- seeded random organisations


@pytest.mark.parametrize("seed", range(40))
def test_the_check_agrees_with_an_independent_tally_over_random_organisations(seed):
    """Accounts, both sources, reconciled and not, deleted, non-bank, shared references and dates, the window edges, small pages and one outage."""
    rng = random.Random(seed)
    with FakeXero(token=TOKEN, max_page_size=rng.choice([1, 2, 3, 1000])) as server:
        accounts = [server.add_account("Bank %d" % rng.randrange(3)) for _ in range(rng.randrange(1, 4))]
        expected = {a: [0, []] for a in accounts}  # account -> [reconciled count, [(source, direction, minor, missing)]]
        days = ["2026-09-30", "2026-10-01", "2026-10-15", "2026-10-31", "2026-11-01"]
        for _ in range(rng.randrange(0, 25)):
            account, day = rng.choice(accounts), rng.choice(days)
            cents = rng.choice([1, 10, 4990, 100000])
            amount = "%d.%02d" % divmod(cents, 100)
            reconciled = rng.choice([True, False, "true", "false"])
            status = rng.choice(["AUTHORISED", "AUTHORISED", "DELETED"])
            counted = status != "DELETED" and "2026-10-01" <= day <= "2026-10-31"
            if rng.random() < 0.5:
                kind, attached = rng.choice(["SPEND", "RECEIVE"]), rng.choice([True, False])
                server.add_bank_transaction(account, day, amount, kind=kind, reconciled=reconciled, attached=attached, status=status, reference="r")
                item = ("bank transaction", "out" if kind == "SPEND" else "in", cents, not attached)
            else:
                kind = rng.choice(["ACCRECPAYMENT", "ACCPAYPAYMENT"])
                on_bank = rng.random() < 0.8
                server.add_payment(account if on_bank else "not-a-bank", day, amount, kind=kind, reconciled=reconciled, status=status, reference="r")
                counted = counted and on_bank
                item = ("payment", "in" if kind == "ACCRECPAYMENT" else "out", cents, False)
            if counted and reconciled in (True, "true"):
                expected[account][0] += 1
            elif counted:
                expected[account][1].append(item)
        if rng.random() < 0.5:
            server.faults.append(Fault(503, {}))
        got = check(server)
        assert {a.account_id for a in got} == set(accounts)
        for a in got:
            count, items = expected[a.account_id]
            assert a.reconciled == count
            assert sorted((i.source, i.direction, i.amount_minor, i.missing_document) for i in a.unreconciled) == sorted(items)