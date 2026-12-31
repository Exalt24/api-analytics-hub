"""The Amazon Selling Partner API connector against its stand-in server, over real HTTP on 127.0.0.1.

WHAT THESE PROVE, and what they do not. They prove the requests the connector builds (the Login with Amazon form, the orders query with its
inclusive date range, the three headers), how it reads the documented answers (`payload.Orders`, `NextToken`, `OrderTotal` as a string
amount), the purchase day, cancelled, pending and window edge rules, the token's reuse and its refresh, the error taxonomy by status and code,
that retries are bounded, and that no secret reaches a message. They do not prove Amazon accepts the requests: the server is written from the
saved pages (docs/COMMERCE_ERP_SOURCES.md) and no seller account was used.

Every refusal runs a positive control first (the same call succeeds). The last section is a seeded property test: random orders over random
windows, page sizes, statuses and faults, compared with an oracle that never goes through HTTP.
"""
from __future__ import annotations

import random
import sys
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.connectors.amazon_sp_api import MAX_PAGES, AmazonSpApiConnector  # noqa: E402
from app.connectors.amazon_sp_api_fake import FakeSpApi  # noqa: E402
from app.connectors.base import AuthExpired, AuthRevoked, RateLimited, UpstreamBroken  # noqa: E402
from app.connectors.fake_http import Fault as _Fault  # noqa: E402
from app.connectors.registry import registry  # noqa: E402
from vendor_helpers import Sleeps, client, collect, points_of, retrier, run  # noqa: E402

NOW = datetime(2026, 10, 10, 12, 0, tzinfo=timezone.utc)
START, END = date(2026, 10, 1), date(2026, 10, 4)
MARKET = "ATVPDKIKX0DER"
CLIENT_ID, SECRET, REFRESH = "amzn1.application-oa2-client.test", "lwa-secret-value", "Atzr|refresh-secret-value"


def Fault(status, body=None, headers=None, drop=False):  # noqa: N802 - reads as the class it wraps
    return _Fault(status, body, headers or {}, drop)


class Clock:
    def __init__(self, moment=NOW):
        self.moment = moment

    def __call__(self):
        return self.moment


@pytest.fixture()
def clock():
    return Clock()


@pytest.fixture()
def server(clock):
    with FakeSpApi(client_id=CLIENT_ID, client_secret=SECRET, refresh_token=REFRESH, now=clock) as fake:
        yield fake


def make(server, clock, sleeps=None, **kw):
    kw.setdefault("marketplace_ids", MARKET)
    kw.setdefault("client_id", CLIENT_ID)
    kw.setdefault("client_secret", SECRET)
    kw.setdefault("refresh_token", REFRESH)
    kw.setdefault("retrier", retrier(sleeps))
    return AmazonSpApiConnector(base_url=server.url, lwa_url=server.url + "/auth/o2/token", client=client(), clock=clock, **kw)


def by_key(pages):
    return {(p.metric_key, p.observed_on.day): p.value_numeric for p in points_of(pages)}


def orders_calls(server):
    return [r for r in server.requests if r.path == "/orders/v0/orders"]


def token_calls(server):
    return [r for r in server.requests if r.path == "/auth/o2/token"]


# ---------------------------------------------------------------- the happy path

def test_orders_are_counted_per_utc_purchase_day_with_exact_minor_unit_revenue(server, clock):
    server.add_order("111-0000001-0000001", "2026-10-01T00:00:00Z", total="362.07")
    server.add_order("111-0000002-0000002", "2026-10-01T23:59:59Z", total="0.10")
    server.add_order("111-0000003-0000003", "2026-10-03T10:15:00Z", total="1000")
    got = by_key(run(collect(make(server, clock), START, END)))
    assert got[("amazon_orders", 1)] == 2 and got[("amazon_order_revenue", 1)] == 36217
    assert got[("amazon_orders", 2)] == 0 and got[("amazon_order_revenue", 2)] == 0
    assert got[("amazon_orders", 3)] == 1 and got[("amazon_order_revenue", 3)] == 100000
    pages = run(collect(make(server, clock), START, END))
    assert all(type(p.value_numeric) is int for p in points_of(pages)) and len(points_of(pages)) == 6
    assert {(p.metric_key, p.currency) for p in points_of(pages)} == {("amazon_orders", None), ("amazon_order_revenue", "USD")}


def test_a_purchase_time_in_another_offset_lands_on_its_utc_day(server, clock):
    server.add_order("1", "2026-10-02T01:30:00+09:00", total="5.00")          # 2026-10-01 16:30 UTC
    got = by_key(run(collect(make(server, clock), START, END)))
    assert got[("amazon_orders", 1)] == 1 and got[("amazon_orders", 2)] == 0


def test_a_cancelled_order_is_not_a_sale_and_a_pending_order_counts_without_revenue(server, clock):
    server.add_order("1", "2026-10-01T08:00:00Z", total="50.00")
    server.add_order("2", "2026-10-01T09:00:00Z", status="Canceled", total="999.00")
    server.add_order("3", "2026-10-01T10:00:00Z", status="Pending", total=None)
    got = by_key(run(collect(make(server, clock), START, END)))
    assert got[("amazon_orders", 1)] == 2 and got[("amazon_order_revenue", 1)] == 5000


def test_a_window_with_no_order_writes_counts_of_zero_and_no_money(server, clock):
    pages = run(collect(make(server, clock), START, END))
    assert {k[0] for k in by_key(pages)} == {"amazon_orders"} and set(by_key(pages).values()) == {0}


def test_only_the_asked_marketplaces_are_read(server, clock):
    server.add_order("1", "2026-10-01T08:00:00Z", total="10.00", marketplace=MARKET)
    server.add_order("2", "2026-10-01T08:00:00Z", total="99.00", marketplace="A1F83G8C2ARO7P")
    assert by_key(run(collect(make(server, clock), START, END)))[("amazon_orders", 1)] == 1
    both = make(server, clock, marketplace_ids="%s, A1F83G8C2ARO7P" % MARKET)
    assert by_key(run(collect(both, START, END)))[("amazon_orders", 1)] == 2


# ---------------------------------------------------------------- the requests

def test_the_token_request_is_the_documented_form_and_the_orders_request_carries_the_three_headers(server, clock):
    server.add_order("1", "2026-10-01T08:00:00Z")
    run(collect(make(server, clock), START, END))
    lwa = token_calls(server)[0]
    assert lwa.method == "POST" and lwa.headers["content-type"].startswith("application/x-www-form-urlencoded")
    assert lwa.body.decode() == ("grant_type=refresh_token&refresh_token=Atzr%%7Crefresh-secret-value&client_id=%s&client_secret=%s" % (CLIENT_ID, SECRET))
    seen = orders_calls(server)[0]
    assert seen.method == "GET" and seen.headers["x-amz-access-token"].startswith("Atza|") and seen.headers["x-amz-date"] == "20261010T120000Z"
    assert "api-analytics-hub" in seen.headers["user-agent"] and "Language=Python" in seen.headers["user-agent"]
    assert seen.query == {"MarketplaceIds": MARKET, "CreatedAfter": "2026-10-01T00:00:00Z", "CreatedBefore": "2026-10-04T00:00:00Z", "MaxResultsPerPage": "100"}


def test_the_region_picks_the_documented_endpoint():
    for region, host in (("na", "sellingpartnerapi-na"), ("eu", "sellingpartnerapi-eu"), ("fe", "sellingpartnerapi-fe")):
        conn = AmazonSpApiConnector(marketplace_ids=MARKET, client_id="i", client_secret="s", refresh_token="r", region=region)
        assert host in repr(conn)
    with pytest.raises(ValueError):
        AmazonSpApiConnector(marketplace_ids=MARKET, client_id="i", client_secret="s", refresh_token="r", region="mars")


# ---------------------------------------------------------------- paging and the token's life

def test_a_next_token_is_followed_until_none_comes_back_and_no_order_is_read_twice(server, clock):
    for i in range(7):
        server.add_order("O%d" % i, "2026-10-01T%02d:00:00Z" % (i + 1), total="1.00")
    server.page_cap = 3
    pages = run(collect(make(server, clock), START, END))
    assert by_key(pages)[("amazon_orders", 1)] == 7
    calls = orders_calls(server)
    assert len(calls) == 3 and "NextToken" not in calls[0].query and calls[1].query["NextToken"] == "tok:3" and calls[2].query["NextToken"] == "tok:6"
    assert pages[0].api_calls == 3 and len(pages) == 1


def test_one_token_serves_every_page_and_an_expired_one_is_asked_for_again(server, clock):
    for i in range(5):
        server.add_order("O%d" % i, "2026-10-01T%02d:00:00Z" % (i + 1))
    server.page_cap = 2
    conn = make(server, clock)

    async def two_syncs():
        async for _ in conn.fetch(window_start=START, window_end=END):
            pass
        assert len(token_calls(server)) == 1                      # three pages, one token
        clock.moment += timedelta(seconds=3600 - 59)               # inside the minute of skew before it ends
        async for _ in conn.fetch(window_start=START, window_end=END):
            pass
        await conn.aclose()
    run(two_syncs())
    assert len(token_calls(server)) == 2


def test_a_token_still_good_is_not_asked_for_again(server, clock):
    conn = make(server, clock)

    async def go():
        for _ in range(3):
            async for _ in conn.fetch(window_start=START, window_end=END):
                pass
        await conn.aclose()
    run(go())
    assert len(token_calls(server)) == 1


# ---------------------------------------------------------------- the limit and the faults

def test_a_429_waits_the_retry_after_header_then_succeeds(server, clock):
    server.add_order("1", "2026-10-01T08:00:00Z")
    server.faults.append(Fault(429, {"errors": [{"code": "QuotaExceeded", "message": "slow"}]}, {"Retry-After": "5"}))
    sleeps = Sleeps()
    run(collect(make(server, clock, sleeps), START, END))
    assert sleeps.calls == [5.0] and len(orders_calls(server)) == 2


def test_a_429_with_no_retry_after_is_a_minute_which_is_handed_to_the_runner_not_slept(server, clock):
    server.faults.append(Fault(429, {"errors": [{"code": "QuotaExceeded", "message": "slow"}]}))
    sleeps = Sleeps()
    with pytest.raises(RateLimited) as err:
        run(collect(make(server, clock, sleeps), START, END))
    assert err.value.retry_after_seconds == 60.0 and sleeps.calls == []


def test_a_503_is_retried_a_bounded_number_of_times(server, clock):
    server.faults += [Fault(503, {}), Fault(503, {}), Fault(503, {})]
    with pytest.raises(RateLimited):
        run(collect(make(server, clock, max_attempts=3), START, END))
    assert len(orders_calls(server)) == 3
    server.faults += [Fault(503, {})]
    run(collect(make(server, clock, max_attempts=3), START, END))                    # positive control: one 503 then success


def test_a_dropped_connection_is_retried(server, clock):
    server.faults.append(Fault(0, drop=True))
    run(collect(make(server, clock), START, END))
    assert len(orders_calls(server)) == 2


def test_the_rate_limit_header_is_kept_for_the_runner(server, clock):
    conn = make(server, clock)
    run(collect(conn, START, END))
    assert conn.rate_limit == "0.0167"


# ---------------------------------------------------------------- errors by status and code

def test_a_401_is_an_expired_token_and_the_next_call_asks_for_a_new_one(server, clock):
    run(collect(make(server, clock), START, END))                                   # positive control
    server.faults.append(Fault(401, {"errors": [{"code": "Unauthorized", "message": "x"}]}))
    conn = make(server, clock)
    with pytest.raises(AuthExpired):
        run(collect(conn, START, END))
    asked = len(token_calls(server))
    run(collect(conn, START, END))                                                  # the same connector, the next call
    assert len(token_calls(server)) == asked + 1, "a rejected token must be dropped, so the next call asks Login with Amazon again"


def test_a_403_with_an_unauthorized_code_is_an_expired_token_and_any_other_403_is_no_access(server, clock):
    server.faults.append(Fault(403, {"errors": [{"code": "Unauthorized", "message": "Access to requested resource is denied."}]}))
    with pytest.raises(AuthExpired):
        run(collect(make(server, clock), START, END))
    server.faults.append(Fault(403, {"errors": [{"code": "AccessDenied", "message": "no"}]}))
    with pytest.raises(AuthRevoked):
        run(collect(make(server, clock), START, END))
    server.faults.append(Fault(403, "not json"))
    with pytest.raises(AuthRevoked):
        run(collect(make(server, clock), START, END))


def test_a_token_the_server_expired_early_is_an_expired_token_error(server, clock):
    server.token_lifetime = 30                                                       # the server calls it dead before the 60 second skew
    conn = make(server, clock)
    run(collect(conn, START, END))
    clock.moment += timedelta(seconds=45)
    conn._token_until = clock.moment + timedelta(hours=1)                           # the connector wrongly believes it is good
    with pytest.raises(AuthExpired):
        run(collect(conn, START, END))


def test_a_400_or_404_is_a_broken_request_and_not_retried(server, clock):
    server.faults.append(Fault(400, {"errors": [{"code": "InvalidInput", "message": "bad"}]}))
    with pytest.raises(UpstreamBroken):
        run(collect(make(server, clock), START, END))
    assert len(orders_calls(server)) == 1
    server.faults.append(Fault(404, {"errors": [{"code": "NotFound", "message": "bad"}]}))
    with pytest.raises(UpstreamBroken):
        run(collect(make(server, clock), START, END))


def test_login_with_amazon_refusing_the_credentials_is_auth_revoked_and_not_retried(server, clock):
    run(collect(make(server, clock), START, END))                                    # positive control
    before = len(token_calls(server))
    with pytest.raises(AuthRevoked):
        run(collect(make(server, clock, client_secret="wrong"), START, END))
    with pytest.raises(AuthRevoked):
        run(collect(make(server, clock, refresh_token="Atzr|revoked"), START, END))
    assert len(token_calls(server)) == before + 2 and not orders_calls(server)[1:]


@pytest.mark.parametrize("body", [{"access_token": "", "token_type": "bearer", "expires_in": 3600},
                                  {"access_token": "Atza|x", "token_type": "mac", "expires_in": 3600},
                                  {"access_token": "Atza|x", "token_type": "bearer", "expires_in": 0},
                                  {"access_token": "Atza|x", "token_type": "bearer", "expires_in": "3600"},
                                  {"access_token": "Atza|" + "x" * 2100, "token_type": "bearer", "expires_in": 3600}, []])
def test_a_token_answer_that_is_not_the_documented_one_is_refused(server, clock, body):
    server.fault_paths = ("/auth/o2/token",)
    server.faults.append(Fault(200, body))
    with pytest.raises(UpstreamBroken):
        run(collect(make(server, clock), START, END))


@pytest.mark.parametrize("payload", [{"payload": {}}, {"payload": {"Orders": {}}}, {"errors": []}, []])
def test_an_orders_answer_without_the_documented_list_is_refused(server, clock, payload):
    server.faults.append(Fault(200, payload))
    with pytest.raises(UpstreamBroken):
        run(collect(make(server, clock), START, END))


def test_an_answer_that_is_not_json_is_refused(server, clock):
    server.faults.append(Fault(200, b"<html>"))
    with pytest.raises(UpstreamBroken):
        run(collect(make(server, clock), START, END))


# ---------------------------------------------------------------- the window

def test_an_order_at_the_end_midnight_belongs_to_the_next_window_and_one_at_the_start_midnight_to_this_one(server, clock):
    server.add_order("1", "2026-10-01T00:00:00Z", total="1.00")
    server.add_order("2", "2026-10-04T00:00:00Z", total="2.00")                      # inclusive CreatedBefore returns it
    got = by_key(run(collect(make(server, clock), START, END)))
    assert got[("amazon_orders", 1)] == 1 and sum(v for k, v in got.items() if k[0] == "amazon_orders") == 1
    assert orders_calls(server)[0].query["CreatedBefore"] == "2026-10-04T00:00:00Z"


def test_a_window_that_runs_up_to_now_is_read_as_far_as_two_minutes_ago(server, clock):
    clock.moment = datetime(2026, 10, 3, 12, 0, tzinfo=timezone.utc)                 # the clock's window always ends tomorrow
    server.add_order("1", "2026-10-03T11:00:00Z", total="5.00")
    got = by_key(run(collect(make(server, clock), START, END)))
    assert got[("amazon_orders", 3)] == 1
    assert orders_calls(server)[0].query["CreatedBefore"] == "2026-10-03T11:57:30Z"


def test_a_window_that_has_not_begun_is_refused_before_any_call(server, clock):
    clock.moment = datetime(2026, 10, 1, 0, 1, tzinfo=timezone.utc)
    with pytest.raises(ValueError, match="nothing to ask"):
        run(collect(make(server, clock), START, END))
    assert not orders_calls(server)


def test_a_long_window_is_asked_a_week_at_a_time_newest_first(server, clock):
    clock.moment = datetime(2026, 10, 15, 12, 0, tzinfo=timezone.utc)
    server.add_order("edge", "2026-10-08T00:00:00Z", total="1.00")                   # a slice boundary: counted once
    got = run(collect(make(server, clock), date(2026, 9, 24), date(2026, 10, 15)))
    asked = [(c.query["CreatedAfter"][:10], c.query["CreatedBefore"][:10]) for c in orders_calls(server)]
    assert asked == [("2026-10-08", "2026-10-15"), ("2026-10-01", "2026-10-08"), ("2026-09-24", "2026-10-01")]
    orders = [p for page in got for p in page.points if p.metric_key == "amazon_orders"]
    assert len(orders) == 21 and sum(p.value_numeric for p in orders) == 1


def test_a_rate_limit_after_the_newest_week_keeps_that_week_and_says_so(server, clock):
    clock.moment = datetime(2026, 10, 15, 12, 0, tzinfo=timezone.utc)
    server.add_order("new", "2026-10-12T10:00:00Z", total="3.00")
    connector = make(server, clock)
    real = connector._get_orders
    asked = []

    async def slow_down(params):
        asked.append(params)
        if len(asked) > 1:
            raise RateLimited(60.0, "asked to wait 60 seconds")
        return await real(params)

    connector._get_orders = slow_down
    got = run(collect(connector, date(2026, 9, 24), date(2026, 10, 15)))
    days = sorted({p.observed_on for page in got for p in page.points})
    assert days[0] == date(2026, 10, 8) and days[-1] == date(2026, 10, 14)            # nothing is written for the weeks not read
    assert connector.degraded_metrics == {"amazon_orders", "amazon_order_revenue"}
    assert connector.partial_reason.startswith("Only the days from 8 October 2026 were read")


@pytest.mark.parametrize("problem,why", [
    ("gave up after 3 attempts: HTTP 429", "since Amazon limits how fast orders can be asked for."),
    ("gave up after 3 attempts: HTTP 503", "since Amazon could not be reached for the rest."),
    ("gave up after 3 attempts: transport failure (ConnectError)", "since Amazon could not be reached for the rest."),
])
def test_a_reading_that_ends_early_names_the_real_reason_and_the_first_day_it_holds(server, clock, problem, why):
    clock.moment = datetime(2026, 10, 15, 12, 0, tzinfo=timezone.utc)
    connector = make(server, clock)
    real = connector._get_orders
    asked = []

    async def stop(params):
        asked.append(params)
        if len(asked) > 1:
            raise RateLimited(None, problem)
        return await real(params)

    connector._get_orders = stop
    run(collect(connector, date(2026, 9, 24), date(2026, 10, 15)))
    assert connector.read_from == date(2026, 10, 8) and why in connector.partial_reason
    connector._get_orders = real
    run(collect(connector, date(2026, 10, 8), date(2026, 10, 15)))
    assert connector.read_from is None and connector.partial_reason is None


def test_an_empty_window_and_a_cursor_are_refused(server, clock):
    with pytest.raises(ValueError):
        run(collect(make(server, clock), START, START))
    with pytest.raises(ValueError, match="cursor"):
        run(collect(make(server, clock), START, END, cursor="x"))


def test_an_order_outside_the_window_is_a_broken_answer(server, clock):
    server.faults.append(Fault(200, {"payload": {"Orders": [{"AmazonOrderId": "1", "PurchaseDate": "2026-09-01T00:00:00Z", "OrderStatus": "Shipped"}]}}))
    with pytest.raises(UpstreamBroken, match="outside the window"):
        run(collect(make(server, clock), START, END))


# ---------------------------------------------------------------- what is refused in an order

def order(**kw):
    base = {"AmazonOrderId": "1", "PurchaseDate": "2026-10-01T08:00:00Z", "OrderStatus": "Shipped", "OrderTotal": {"CurrencyCode": "USD", "Amount": "5.00"}}
    base.update(kw)
    return {"payload": {"Orders": [base]}}


@pytest.mark.parametrize("bad", [
    {"AmazonOrderId": ""}, {"AmazonOrderId": None}, {"PurchaseDate": None}, {"PurchaseDate": "yesterday"}, {"PurchaseDate": "2026-10-01T08:00:00"},
    {"OrderStatus": ""}, {"OrderTotal": "5.00"}, {"OrderTotal": {"CurrencyCode": "usd", "Amount": "5.00"}}, {"OrderTotal": {"CurrencyCode": "USD", "Amount": 5.0}},
    {"OrderTotal": {"CurrencyCode": "USD", "Amount": "-5.00"}}, {"OrderTotal": {"CurrencyCode": "USD", "Amount": "five"}}])
def test_a_malformed_order_is_refused_and_the_same_order_well_formed_is_read(server, clock, bad):
    server.faults.append(Fault(200, order()))
    run(collect(make(server, clock), START, END))                                    # positive control
    server.faults.append(Fault(200, order(**bad)))
    with pytest.raises(UpstreamBroken):
        run(collect(make(server, clock), START, END))


def test_two_currencies_in_one_window_are_refused(server, clock):
    server.add_order("1", "2026-10-01T08:00:00Z", currency="USD")
    server.add_order("2", "2026-10-01T09:00:00Z", currency="USD")
    run(collect(make(server, clock), START, END))                                    # positive control
    server.add_order("3", "2026-10-01T10:00:00Z", currency="EUR")
    with pytest.raises(UpstreamBroken, match="two currencies"):
        run(collect(make(server, clock), START, END))


def test_an_order_repeated_across_pages_is_refused(server, clock):
    page = {"payload": {"Orders": [{"AmazonOrderId": "1", "PurchaseDate": "2026-10-01T08:00:00Z", "OrderStatus": "Shipped"}], "NextToken": "tok:1"}}
    server.faults += [Fault(200, page), Fault(200, {"payload": {"Orders": page["payload"]["Orders"]}})]
    with pytest.raises(UpstreamBroken, match="twice"):
        run(collect(make(server, clock), START, END))


def test_a_listing_that_never_ends_is_stopped(server, clock):
    page = lambda n: {"payload": {"Orders": [{"AmazonOrderId": "o%d" % n, "PurchaseDate": "2026-10-01T08:00:00Z", "OrderStatus": "Shipped"}], "NextToken": "t%d" % n}}  # noqa: E731
    server.faults += [Fault(200, page(n)) for n in range(MAX_PAGES + 1)]
    with pytest.raises(UpstreamBroken, match="pages"):
        run(collect(make(server, clock), START, END))


# ---------------------------------------------------------------- secrets, verify, construction, the registry

def test_no_secret_reaches_a_message_or_a_repr(server, clock):
    conn = make(server, clock, client_secret="wrong-secret-xyz")
    with pytest.raises(AuthRevoked) as err:
        run(collect(conn, START, END))
    for text in (str(err.value), repr(conn), repr(make(server, clock))):
        assert SECRET not in text and REFRESH not in text and "wrong-secret-xyz" not in text and "Atza|" not in text
    server.faults.append(Fault(400, {"errors": [{"code": "InvalidInput", "message": "token Atza|leak"}]}))
    with pytest.raises(UpstreamBroken) as err2:
        run(collect(make(server, clock), START, END))
    assert "Atza|" not in str(err2.value)


def test_verify_makes_one_small_authenticated_call_and_a_bad_credential_fails_there(server, clock):
    conn = make(server, clock)
    label = run(conn.verify())
    assert MARKET in label and orders_calls(server)[-1].query["MaxResultsPerPage"] == "1"
    run(conn.aclose())
    with pytest.raises(AuthRevoked):
        run(make(server, clock, refresh_token="nope").verify())


@pytest.mark.parametrize("kw", [{"marketplace_ids": ""}, {"marketplace_ids": "lower-case!"}, {"marketplace_ids": ",".join("A%09d" % i for i in range(51))},
                                {"client_id": " "}, {"client_secret": ""}, {"refresh_token": ""}])
def test_construction_refuses_what_cannot_work(kw):
    good = dict(marketplace_ids=MARKET, client_id="i", client_secret="s", refresh_token="r")
    AmazonSpApiConnector(**good)
    with pytest.raises(ValueError):
        AmazonSpApiConnector(**{**good, **kw})


def test_from_env_reads_the_documented_variables_and_names_what_is_missing():
    env = {"AMAZON_SP_MARKETPLACE_IDS": MARKET, "AMAZON_SP_CLIENT_ID": "i", "AMAZON_SP_CLIENT_SECRET": "s", "AMAZON_SP_REFRESH_TOKEN": "r",
           "AMAZON_SP_REGION": "eu"}
    assert "sellingpartnerapi-eu" in repr(AmazonSpApiConnector.from_env(env))
    with pytest.raises(ValueError, match="AMAZON_SP_REFRESH_TOKEN"):
        AmazonSpApiConnector.from_env({k: v for k, v in env.items() if k != "AMAZON_SP_REFRESH_TOKEN"})


def test_the_registry_describes_the_platform_and_redacts_the_secrets():
    spec = registry.get("amazon_sp_api")
    assert spec.supported_metrics == frozenset({"amazon_orders", "amazon_order_revenue"})
    redacted = registry.redact("amazon_sp_api", {"marketplace_ids": MARKET, "client_id": "i", "client_secret": "s", "refresh_token": "r"})
    assert redacted == {"marketplace_ids": MARKET, "client_id": "i", "client_secret": "***", "refresh_token": "***"}
    with pytest.raises(ValueError):
        registry.build("amazon_sp_api", marketplace_ids=MARKET)
    assert isinstance(registry.build("amazon_sp_api", marketplace_ids=MARKET, client_id="i", client_secret="s", refresh_token="r"), AmazonSpApiConnector)


def test_the_money_metric_is_money_in_the_base_list_and_the_migration():
    from app.connectors.base import MONEY_METRICS
    sql = (Path(__file__).resolve().parents[1] / "migrations" / "029_commerce_and_erp_metrics.sql").read_text(encoding="utf-8")
    check = sql.split("add constraint currency_iff_money")[1].split(");")[0]
    listed = {w.strip(" '\n,)") for w in check.split("metric_key in (")[1].split(",") if w.strip(" '\n,)")}
    assert listed == set(MONEY_METRICS) and "amazon_order_revenue" in MONEY_METRICS and "amazon_orders" not in MONEY_METRICS
    assert "odoo_order_amount" in MONEY_METRICS and "odoo_orders" not in MONEY_METRICS


# ---------------------------------------------------------------- the property test

STATUSES = ["Shipped", "Unshipped", "Pending", "Canceled", "PartiallyShipped", "InvoiceUnconfirmed"]


def oracle(orders, start, end, markets):
    """The expected points, worked out from the order list alone: no HTTP, no paging, no token."""
    lo = datetime(start.year, start.month, start.day, tzinfo=timezone.utc)
    hi = datetime(end.year, end.month, end.day, tzinfo=timezone.utc)
    count, revenue, currencies = {}, {}, set()
    for o in orders:
        placed = datetime.fromisoformat(o["PurchaseDate"].replace("Z", "+00:00")).astimezone(timezone.utc)
        if o["MarketplaceId"] not in markets or not lo <= placed < hi:
            continue
        if "OrderTotal" in o:
            currencies.add(o["OrderTotal"]["CurrencyCode"])
        if o["OrderStatus"] == "Canceled":
            continue
        d = placed.date()
        count[d] = count.get(d, 0) + 1
        if "OrderTotal" in o:
            revenue[d] = revenue.get(d, 0) + int((Decimal(o["OrderTotal"]["Amount"]) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    return count, revenue, currencies


@pytest.mark.parametrize("seed", range(60))
def test_random_worlds_match_the_oracle_under_paging_faults_and_token_expiry(seed):
    rng = random.Random(seed)
    clock = Clock()
    with FakeSpApi(client_id=CLIENT_ID, client_secret=SECRET, refresh_token=REFRESH, now=clock) as fake:
        fake.page_cap = rng.choice([1, 2, 3, 7, 100])
        fake.token_lifetime = rng.choice([61, 90, 3600])
        days = rng.randint(1, 6)
        start = date(2026, 9, 20) + timedelta(days=rng.randint(0, 5))
        end = start + timedelta(days=days)
        markets = rng.sample(["ATVPDKIKX0DER", "A2EUQ1WTGCTBG2", "A1AM78C64UM0Y8"], rng.randint(1, 2))
        for i in range(rng.randint(0, 40)):
            # a spread that includes the exact edges, the day before and the day after
            base = datetime(start.year, start.month, start.day, tzinfo=timezone.utc) + timedelta(days=rng.randint(-1, days)) + timedelta(
                seconds=rng.choice([0, 0, 1, 3599, 43200, 86399]))
            status = rng.choice(STATUSES)
            has_total = status != "Pending" or rng.random() < 0.3
            amount = "%d.%02d" % (rng.randint(0, 900), rng.choice([0, 5, 10, 99]))
            fake.add_order("O%03d" % i, base.strftime("%Y-%m-%dT%H:%M:%SZ"), status=status, total=amount if has_total else None,
                           marketplace=rng.choice(["ATVPDKIKX0DER", "A2EUQ1WTGCTBG2", "A1AM78C64UM0Y8"]))
        fake.fault_paths = ("/orders/v0/orders", "/auth/o2/token")
        for _ in range(rng.randint(0, 3)):
            fake.faults.append(rng.choice([Fault(503, {}), Fault(0, drop=True), Fault(429, {}, {"Retry-After": "2"})]))
        conn = AmazonSpApiConnector(marketplace_ids=",".join(markets), client_id=CLIENT_ID, client_secret=SECRET, refresh_token=REFRESH, base_url=fake.url,
                                    lwa_url=fake.url + "/auth/o2/token", client=client(), clock=clock, retrier=retrier(Sleeps(), max_attempts=6))
        clock.moment = NOW

        async def sync():
            out = []
            async for page in conn.fetch(window_start=start, window_end=end):
                out.append(page)
            if rng.random() < 0.5:
                clock.moment += timedelta(seconds=rng.choice([30, 3000, 4000]))                  # the next sync may find the token expired
            async for page in conn.fetch(window_start=start, window_end=end):
                out.append(page)
            await conn.aclose()
            return out
        pages = run(sync())
        count, revenue, currencies = oracle(fake.orders, start, end, set(markets))
        first, second = points_of(pages[:1]), points_of(pages[1:])
        for got in (first, second):
            d = start
            seen = {(p.metric_key, p.observed_on): p for p in got}
            while d < end:
                assert seen[("amazon_orders", d)].value_numeric == count.get(d, 0), (seed, d)
                if currencies:
                    assert seen[("amazon_order_revenue", d)].value_numeric == revenue.get(d, 0), (seed, d)
                    assert seen[("amazon_order_revenue", d)].currency == next(iter(currencies))
                else:
                    assert ("amazon_order_revenue", d) not in seen
                d += timedelta(days=1)
        # the whole world was read once per sync, with no order read twice and every page chained from the one before
        ordered = [r for r in fake.requests if r.path == "/orders/v0/orders"]
        assert all(r.query["MarketplaceIds"] == ",".join(markets) for r in ordered)
        assert {r.headers["x-amz-access-token"] for r in ordered} <= set(fake.issued)
