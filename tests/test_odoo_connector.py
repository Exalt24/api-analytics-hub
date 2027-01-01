"""The Odoo connector against its stand-in server, over real HTTP on 127.0.0.1.

WHAT THESE PROVE, and what they do not. They prove the request the connector builds (the JSON-2 path, the bearer key, the database header, the domain with its
half open UTC range, the stable order, limit and offset), how it reads the documented answer (a list of records, a many2one as `[id, "USD"]`, `amount_total` as a
JSON number read as an exact decimal), the confirmed-only and UTC day rules, the error taxonomy by status, that retries are bounded and that no key reaches a message.
They do not prove a given Odoo accepts the request: the stand-in is written from the saved page (docs/COMMERCE_ERP_SOURCES.md). The same requests were also run
against a real Odoo 19 Community server (scripts/odoo_live_check.py, record in docs/test-runs/).

Every refusal runs a positive control first. The last section is a seeded property test against an oracle that never goes through HTTP.
"""
from __future__ import annotations

import json
import random
import sys
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.connectors.base import AuthExpired, AuthRevoked, RateLimited, UpstreamBroken  # noqa: E402
from app.connectors.fake_http import Fault as _Fault  # noqa: E402
from app.connectors.odoo import MAX_PAGES, PAGE_SIZE, OdooConnector  # noqa: E402
from app.connectors.odoo_fake import FakeOdoo, error_body  # noqa: E402
from app.connectors.registry import registry  # noqa: E402
from vendor_helpers import Sleeps, client, collect, points_of, retrier, run  # noqa: E402

KEY, DB = "odoo-api-key-secret-0001", "proof"
START, END = date(2026, 10, 1), date(2026, 10, 4)


def Fault(status, body=None, headers=None, drop=False):  # noqa: N802
    return _Fault(status, body, headers or {}, drop)


@pytest.fixture()
def server():
    with FakeOdoo(api_key=KEY, database=DB) as fake:
        yield fake


def make(server, sleeps=None, **kw):
    kw.setdefault("api_key", KEY)
    kw.setdefault("database", DB)
    kw.setdefault("retrier", retrier(sleeps))
    return OdooConnector(base_url=server.url, client=client(), **kw)


def by_key(pages):
    return {(p.metric_key, p.observed_on.day): p.value_numeric for p in points_of(pages)}


def calls(server):
    return [r for r in server.requests if r.path.startswith("/json/2/")]


# ---------------------------------------------------------------- the happy path

def test_confirmed_orders_are_counted_per_utc_order_day_with_exact_minor_unit_totals(server):
    server.add_order("2026-10-01 00:00:00", "362.07")
    server.add_order("2026-10-01 23:59:59", "0.10")
    server.add_order("2026-10-03 10:15:00", "1000", state="done")
    pages = run(collect(make(server), START, END))
    got = by_key(pages)
    assert got[("odoo_orders", 1)] == 2 and got[("odoo_order_amount", 1)] == 36217
    assert got[("odoo_orders", 2)] == 0 and got[("odoo_order_amount", 2)] == 0
    assert got[("odoo_orders", 3)] == 1 and got[("odoo_order_amount", 3)] == 100000
    assert all(type(p.value_numeric) is int for p in points_of(pages)) and len(points_of(pages)) == 6
    assert {(p.metric_key, p.currency) for p in points_of(pages)} == {("odoo_orders", None), ("odoo_order_amount", "USD")}


def test_a_quotation_and_a_cancelled_order_are_not_sales(server):
    server.add_order("2026-10-01 08:00:00", "50.00")
    server.add_order("2026-10-01 09:00:00", "999.00", state="draft")
    server.add_order("2026-10-01 10:00:00", "999.00", state="cancel")
    server.add_order("2026-10-01 11:00:00", "999.00", state="sent")
    got = by_key(run(collect(make(server), START, END)))
    assert got[("odoo_orders", 1)] == 1 and got[("odoo_order_amount", 1)] == 5000


def test_a_sum_of_tenths_is_exact_because_json_numbers_are_read_as_decimals(server):
    for _ in range(30):
        server.add_order("2026-10-01 08:00:00", "0.10")
    assert by_key(run(collect(make(server), START, END)))[("odoo_order_amount", 1)] == 300


def test_the_window_edges_are_half_open(server):
    server.add_order("2026-09-30 23:59:59", "1.00")
    server.add_order("2026-10-01 00:00:00", "2.00")
    server.add_order("2026-10-03 23:59:59", "4.00")
    server.add_order("2026-10-04 00:00:00", "8.00")
    got = by_key(run(collect(make(server), START, END)))
    assert sum(v for k, v in got.items() if k[0] == "odoo_order_amount") == 600 and got[("odoo_orders", 1)] == 1


def test_a_window_with_no_order_writes_counts_of_zero_and_no_money(server):
    got = by_key(run(collect(make(server), START, END)))
    assert {k[0] for k in got} == {"odoo_orders"} and set(got.values()) == {0}


# ---------------------------------------------------------------- the request

def test_the_request_is_the_documented_one(server):
    server.add_order("2026-10-01 08:00:00", "5.00")
    run(collect(make(server), START, END))
    seen = calls(server)[0]
    assert seen.method == "POST" and seen.path == "/json/2/sale.order/search_read"
    assert seen.headers["authorization"] == "bearer " + KEY and seen.headers["x-odoo-database"] == DB
    assert seen.headers["content-type"].startswith("application/json") and "api-analytics-hub" in seen.headers["user-agent"]
    assert json.loads(seen.body) == {
        "domain": [["state", "in", ["sale", "done"]], ["date_order", ">=", "2026-10-01 00:00:00"], ["date_order", "<", "2026-10-04 00:00:00"]],
        "fields": ["date_order", "state", "amount_total", "currency_id"], "order": "date_order, id", "limit": 1000, "offset": 0}


def test_no_database_header_is_sent_when_none_is_given():
    with FakeOdoo(api_key=KEY, database=None) as fake:
        run(collect(make(fake, database=None), START, END))
        assert "x-odoo-database" not in calls(fake)[0].headers


# ---------------------------------------------------------------- paging

def test_pages_are_read_by_offset_until_a_short_page_and_no_order_is_read_twice(server):
    for i in range(PAGE_SIZE + 5):
        server.add_order("2026-10-01 %02d:%02d:00" % (i // 60 % 24, i % 60), "1.00")
    pages = run(collect(make(server), START, END))
    assert by_key(pages)[("odoo_orders", 1)] == PAGE_SIZE + 5 and len(pages) == 1 and pages[0].api_calls == 2
    assert [json.loads(r.body)["offset"] for r in calls(server)] == [0, PAGE_SIZE]


def test_a_page_that_is_exactly_full_is_followed_by_one_more_call(server):
    for i in range(PAGE_SIZE):
        server.add_order("2026-10-01 %02d:%02d:00" % (i // 60 % 24, i % 60), "1.00")
    run(collect(make(server), START, END))
    assert len(calls(server)) == 2


def test_a_listing_that_never_ends_is_stopped(server):
    row = lambda n: {"id": n, "date_order": "2026-10-01 08:00:00", "state": "sale", "amount_total": 1, "currency_id": [1, "USD"]}  # noqa: E731
    for n in range(MAX_PAGES):
        server.faults.append(Fault(200, [row(n * PAGE_SIZE + i + 1) for i in range(PAGE_SIZE)]))
    with pytest.raises(UpstreamBroken, match="pages"):
        run(collect(make(server), START, END))


# ---------------------------------------------------------------- errors by status

def test_a_401_asks_for_a_new_key_and_is_not_retried(server):
    run(collect(make(server), START, END))                                            # positive control
    before = len(calls(server))
    with pytest.raises(AuthExpired, match="three months"):
        run(collect(make(server, api_key="wrong-key"), START, END))
    assert len(calls(server)) == before + 1


def test_a_403_is_no_access_for_this_user(server):
    run(collect(make(server), START, END))
    server.can_read_orders = False
    with pytest.raises(AuthRevoked, match="AccessError"):
        run(collect(make(server), START, END))


def test_a_missing_sale_module_or_database_is_a_broken_setup_and_not_retried(server):
    server.sale_installed = False
    with pytest.raises(UpstreamBroken):
        run(collect(make(server), START, END))
    server.sale_installed = True
    run(collect(make(server), START, END))
    with pytest.raises(UpstreamBroken):
        run(collect(make(server, database="other"), START, END))
    assert len(calls(server)) == 3


def test_a_429_waits_the_retry_after_then_succeeds_and_a_long_wait_is_handed_to_the_runner(server):
    server.faults.append(Fault(429, error_body("x", "slow"), {"Retry-After": "7"}))
    sleeps = Sleeps()
    run(collect(make(server, sleeps), START, END))
    assert sleeps.calls == [7.0]
    server.faults.append(Fault(429, error_body("x", "slow"), {"Retry-After": "300"}))
    with pytest.raises(RateLimited) as err:
        run(collect(make(server, sleeps), START, END))
    assert err.value.retry_after_seconds == 300.0 and sleeps.calls == [7.0]


def test_a_500_is_retried_a_bounded_number_of_times_and_a_dropped_connection_too(server):
    server.faults += [Fault(500, error_body("psycopg2.OperationalError", "down"))] * 3
    with pytest.raises(RateLimited):
        run(collect(make(server, retrier=retrier(max_attempts=3)), START, END))
    assert len(calls(server)) == 3
    server.faults += [Fault(0, drop=True)]
    run(collect(make(server, retrier=retrier(max_attempts=3)), START, END))


@pytest.mark.parametrize("answer", ["not json", {"a": 1}, [[1]], [{"id": True}], [{"id": 1}]])
def test_an_answer_that_is_not_a_list_of_orders_is_refused(server, answer):
    server.faults.append(Fault(200, answer.encode() if isinstance(answer, str) else answer))
    with pytest.raises(UpstreamBroken):
        run(collect(make(server), START, END))


def order(**kw):
    base = {"id": 1, "date_order": "2026-10-01 08:00:00", "state": "sale", "amount_total": 5.5, "currency_id": [1, "USD"]}
    base.update(kw)
    return [base]


@pytest.mark.parametrize("bad", [{"date_order": None}, {"date_order": "2026-10-01"}, {"date_order": "2026-13-01 08:00:00"}, {"date_order": "2026-09-01 08:00:00"},
                                 {"state": "draft"}, {"currency_id": False}, {"currency_id": [1]}, {"currency_id": [1, "usd"]}, {"amount_total": "5.5"},
                                 {"amount_total": True}, {"amount_total": -1}, {"id": 1.5}])
def test_a_malformed_order_is_refused_and_the_same_order_well_formed_is_read(server, bad):
    server.faults.append(Fault(200, order()))
    run(collect(make(server), START, END))
    server.faults.append(Fault(200, order(**bad)))
    with pytest.raises(UpstreamBroken):
        run(collect(make(server), START, END))


def test_two_currencies_are_kept_apart_rather_than_added(server):
    server.add_order("2026-10-01 08:00:00", "1.00")
    server.add_order("2026-10-01 09:00:00", "2.00", currency="EUR")
    pages = run(collect(make(server), START, date(2026, 10, 2)))
    assert {p.currency: p.value_numeric for p in points_of(pages) if p.metric_key == "odoo_order_amount"} == {"USD": 100, "EUR": 200}


def test_a_repeated_order_is_refused(server):
    server.add_order("2026-10-01 08:00:00", "1.00")
    run(collect(make(server), START, END))
    rows = order() + order()
    server.faults.append(Fault(200, rows))
    with pytest.raises(UpstreamBroken, match="twice"):
        run(collect(make(server), START, END))


def test_an_empty_window_and_a_cursor_are_refused(server):
    with pytest.raises(ValueError):
        run(collect(make(server), START, START))
    with pytest.raises(ValueError, match="cursor"):
        run(collect(make(server), START, END, cursor="x"))


# ---------------------------------------------------------------- the key, verify, construction, the registry

def test_the_key_never_reaches_a_message_or_a_repr(server):
    conn = make(server, api_key="wrong-key-xyz")
    with pytest.raises(AuthExpired) as err:
        run(collect(conn, START, END))
    for text in (str(err.value), repr(conn), repr(make(server))):
        assert KEY not in text and "wrong-key-xyz" not in text
    server.faults.append(Fault(500, {"name": "odoo.exceptions.UserError", "message": "boom " + KEY, "debug": "Traceback ... " + KEY}))
    server.faults += [Fault(500, {"name": "odoo.exceptions.UserError", "message": "boom " + KEY, "debug": "Traceback ... " + KEY})] * 5
    with pytest.raises(RateLimited) as err2:
        run(collect(make(server), START, END))
    assert KEY not in str(err2.value) and "Traceback" not in str(err2.value)


def test_verify_counts_confirmed_orders_and_a_user_who_cannot_read_them_fails_there(server):
    server.add_order("2026-10-01 08:00:00", "1.00")
    server.add_order("2026-10-01 08:00:00", "1.00", state="draft")
    label = run(make(server).verify())
    assert label == "Odoo proof: 1 confirmed sales orders"
    server.can_read_orders = False
    with pytest.raises(AuthRevoked):
        run(make(server).verify())


@pytest.mark.parametrize("kw", [{"base_url": ""}, {"base_url": "mycompany.example.com"}, {"api_key": " "}, {"database": "bad name"}, {"database": ";drop"}])
def test_construction_refuses_what_cannot_work(kw):
    good = dict(base_url="https://x.example.com", api_key="k", database="d")
    OdooConnector(**good)
    with pytest.raises(ValueError):
        OdooConnector(**{**good, **kw})


def test_from_env_reads_the_documented_variables_and_names_what_is_missing():
    env = {"ODOO_BASE_URL": "https://x.example.com", "ODOO_API_KEY": "k", "ODOO_DATABASE": "d"}
    assert "database='d'" in repr(OdooConnector.from_env(env))
    with pytest.raises(ValueError, match="ODOO_API_KEY"):
        OdooConnector.from_env({"ODOO_BASE_URL": "https://x.example.com"})


def test_the_registry_describes_the_platform_and_redacts_the_key():
    spec = registry.get("odoo")
    assert spec.supported_metrics == frozenset({"odoo_orders", "odoo_order_amount"})
    assert registry.redact("odoo", {"base_url": "https://x", "database": "d", "api_key": "k"}) == {"base_url": "https://x", "database": "d", "api_key": "***"}
    assert isinstance(registry.build("odoo", base_url="https://x.example.com", database="d", api_key="k"), OdooConnector)


# ---------------------------------------------------------------- the property test

def oracle(orders, start, end):
    lo, hi = datetime(start.year, start.month, start.day), datetime(end.year, end.month, end.day)
    count, amount = {}, {}
    for o in orders:
        placed = datetime.strptime(o["date_order"], "%Y-%m-%d %H:%M:%S")
        if o["state"] not in ("sale", "done") or not lo <= placed < hi:
            continue
        d = placed.date()
        count[d] = count.get(d, 0) + 1
        amount[d] = amount.get(d, 0) + int((o["amount_total"] * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    return count, amount


@pytest.mark.parametrize("seed", range(60))
def test_random_worlds_match_the_oracle_under_paging_and_faults(seed):
    rng = random.Random(seed)
    with FakeOdoo(api_key=KEY, database=DB) as fake:
        days = rng.randint(1, 6)
        start = date(2026, 9, 20) + timedelta(days=rng.randint(0, 5))
        end = start + timedelta(days=days)
        for _ in range(rng.choice([0, 3, 40, PAGE_SIZE - 1, PAGE_SIZE, PAGE_SIZE + 1, 2 * PAGE_SIZE + 3])):
            base = datetime(start.year, start.month, start.day) + timedelta(days=rng.randint(-1, days)) + timedelta(seconds=rng.choice([0, 0, 1, 3599, 43200, 86399]))
            fake.add_order(base.strftime("%Y-%m-%d %H:%M:%S"), "%d.%02d" % (rng.randint(0, 900), rng.choice([0, 5, 10, 99])),
                           state=rng.choice(["sale", "sale", "done", "draft", "sent", "cancel"]))
        for _ in range(rng.randint(0, 3)):
            fake.faults.append(rng.choice([Fault(503, {}), Fault(0, drop=True), Fault(429, {}, {"Retry-After": "2"}), Fault(500, error_body("x", "y"))]))
        pages = run(collect(make(fake, retrier=retrier(Sleeps(), max_attempts=6)), start, end))
        count, amount = oracle(fake.orders, start, end)
        got = {(p.metric_key, p.observed_on): p for p in points_of(pages)}
        d = start
        while d < end:
            assert got[("odoo_orders", d)].value_numeric == count.get(d, 0), (seed, d)
            if count:
                assert got[("odoo_order_amount", d)].value_numeric == amount.get(d, 0) and got[("odoo_order_amount", d)].currency == "USD"
            else:
                assert ("odoo_order_amount", d) not in got
            d += timedelta(days=1)
        assert all(json.loads(r.body)["limit"] == PAGE_SIZE and json.loads(r.body)["order"] == "date_order, id" for r in calls(fake))


# ---------------------------------------------------------------- what a real Odoo 19 answered (docs/test-runs/2026-12-05-odoo-live.txt)

def test_a_bad_domain_is_a_500_valueerror_in_a_real_odoo_and_is_not_retried(server):
    server.faults.append(Fault(500, error_body("builtins.ValueError", "Invalid field sale.order.nofield in condition ('nofield', '=', 1)")))
    with pytest.raises(UpstreamBroken, match="could not run the query"):
        run(collect(make(server), START, END))
    assert len(calls(server)) == 1
    server.faults.append(Fault(500, error_body("psycopg2.OperationalError", "down")))
    run(collect(make(server), START, END))                                            # a 500 of another kind is retried, and then succeeds


def test_an_unknown_database_is_an_html_404_and_a_missing_content_type_an_html_415_and_neither_is_retried(server):
    for status, html in ((404, b"<!DOCTYPE html><title>404 Not Found</title>"), (415, b"<!doctype html><title>415 Unsupported Media Type</title>")):
        server.faults.append(Fault(status, html))
        with pytest.raises(UpstreamBroken):
            run(collect(make(server), START, END))
    assert len(calls(server)) == 2
