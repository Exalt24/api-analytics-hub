"""The Lazada Open Platform connector against its stand-in server, over real HTTP on 127.0.0.1.

WHAT THESE PROVE, and what they do not. They prove the signature (the saved page's own worked example is reproduced, and the stand-in recomputes every
signature on its own), the requests the connector builds (the ISO range with its offset, the offset paging, the order id list of at most 50), how it reads
the documented answers (`code` "0", `data.orders`, `countTotal`, one row per unit with `status`, `paid_price` and `currency`), the status, return and currency
rules, the token's life (one refresh when `IllegalAccessToken` comes back, the new pair handed on), the error taxonomy, that retries are bounded and that no
secret reaches a message. They do not prove Lazada accepts the requests: the server is written from the saved pages (docs/MARKETPLACE_SOURCES.md) and no
seller account or app was used.

Every refusal runs a positive control first (the same call succeeds). The last section is a seeded property test against an oracle that never goes through HTTP.
"""
from __future__ import annotations

import random
import sys
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.connectors.base import AuthExpired, AuthRevoked, ProtectedDataDenied, RateLimited, UpstreamBroken  # noqa: E402
from app.connectors.fake_http import Fault as _Fault  # noqa: E402
from app.connectors.lazada import HOSTS, ITEMS_BATCH, MAX_PAGES, LazadaConnector, sign  # noqa: E402
from app.connectors.lazada_fake import FakeLazada  # noqa: E402
from app.connectors.registry import registry  # noqa: E402
from vendor_helpers import Sleeps, client, collect, points_of, retrier, run  # noqa: E402

NOW = datetime(2026, 10, 10, 12, 0, tzinfo=timezone.utc)
START, END = date(2026, 10, 1), date(2026, 10, 4)
APP_KEY, SECRET = "123456", "stand-in-app-secret"
ACCESS, REFRESH = "access-one", "refresh-one"


def Fault(status, body=None, headers=None, drop=False):  # noqa: N802 - reads as the class it wraps
    return _Fault(status, body, headers or {}, drop)


def err(code, message="x"):
    return {"code": code, "type": "ISV", "message": message, "request_id": "r"}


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
    with FakeLazada(app_key=APP_KEY, app_secret=SECRET, access_token=ACCESS, refresh_token=REFRESH, now=clock) as fake:
        yield fake


def make(server, clock, sleeps=None, **kw):
    kw.setdefault("app_key", APP_KEY)
    kw.setdefault("app_secret", SECRET)
    kw.setdefault("country", "ph")
    kw.setdefault("access_token", ACCESS)
    kw.setdefault("refresh_token", REFRESH)
    kw.setdefault("retrier", retrier(sleeps))
    return LazadaConnector(base_url=server.url, auth_url=server.url, client=client(), clock=clock, **kw)


def by_key(pages):
    return {(p.metric_key, p.observed_on.day): p.value_numeric for p in points_of(pages)}


def calls(server, path):
    return [r for r in server.requests if r.path == path]


# ---------------------------------------------------------------- the signature

def test_the_saved_pages_worked_example_signature_is_reproduced():
    params = {"app_key": "123456", "access_token": "test", "timestamp": "1517820392000", "sign_method": "sha256", "order_id": "1234"}
    assert sign("helloworld", "/order/get", params) == "4190D32361CFB9581350222F345CB77F3B19F0E31D162316848A2C1FFD5FAB4A"


def test_the_signature_ignores_the_sign_parameter_and_empty_values_and_depends_on_every_other_input():
    base = {"app_key": "k", "timestamp": "1", "sign_method": "sha256", "access_token": "t"}
    good = sign("s", "/orders/get", base)
    assert sign("s", "/orders/get", {**base, "sign": "ANYTHING", "empty": ""}) == good
    for changed in (sign("s2", "/orders/get", base), sign("s", "/orders/items/get", base), sign("s", "/orders/get", {**base, "timestamp": "2"}),
                    sign("s", "/orders/get", {**base, "extra": "1"})):
        assert changed != good
    assert good == good.upper() and len(good) == 64


def test_every_call_carries_the_signed_system_parameters_and_the_stand_in_recomputes_the_signature(server, clock):
    server.add_order("1001", "2026-10-01T08:00:00+08:00")
    run(collect(make(server, clock), START, END))
    seen = calls(server, "/orders/get")[0]
    assert seen.method == "GET" and seen.query["app_key"] == APP_KEY and seen.query["sign_method"] == "sha256" and seen.query["access_token"] == ACCESS
    assert seen.query["timestamp"] == str(int(NOW.timestamp()) * 1000)
    assert seen.query["sign"] == sign(SECRET, "/orders/get", {k: v for k, v in seen.query.items() if k != "sign"})


def test_a_wrong_app_secret_is_refused_by_the_stand_in_as_a_bad_signature_and_a_stale_timestamp_is_refused(server, clock):
    run(collect(make(server, clock), START, END))                                    # positive control
    with pytest.raises(AuthRevoked):
        run(collect(make(server, clock, app_secret="not-the-secret"), START, END))
    with pytest.raises(UpstreamBroken):
        run(collect(make(server, Clock(NOW - timedelta(hours=3))), START, END))
    run(collect(make(server, Clock(NOW - timedelta(minutes=90))), START, END))      # positive control: inside the 7200 seconds


# ---------------------------------------------------------------- the happy path

def test_orders_are_counted_per_utc_creation_day_with_one_row_per_unit(server, clock):
    server.add_order("1001", "2026-10-01T00:00:00+00:00", items=[("shipped", "362.07")])
    server.add_order("1002", "2026-10-02T07:59:59+08:00", items=[("delivered", "0.10"), ("delivered", "0.10")])      # 2026-10-01 23:59:59 UTC
    server.add_order("1003", "2026-10-03T10:15:00+00:00", items=[("delivered", "1000")])
    pages = run(collect(make(server, clock), START, END))
    got = by_key(pages)
    assert got[("orders", 1)] == 2 and got[("gross_sales", 1)] == 36227 and got[("units_sold", 1)] == 3
    assert got[("orders", 2)] == 0 and got[("gross_sales", 2)] == 0
    assert got[("orders", 3)] == 1 and got[("gross_sales", 3)] == 100000
    assert all(type(p.value_numeric) is int for p in points_of(pages)) and len(points_of(pages)) == 3 * 6
    assert {(p.metric_key, p.currency) for p in points_of(pages)} == {("orders", None), ("cancelled_orders", None), ("units_sold", None), ("gross_sales", "PHP"),
                                                                       ("refunds", "PHP"), ("net_sales", "PHP")}


def test_an_order_in_another_offset_lands_on_its_utc_day(server, clock):
    server.add_order("1001", "2026-10-02T01:30:00+09:00")                           # 2026-10-01 16:30 UTC
    got = by_key(run(collect(make(server, clock), START, END)))
    assert got[("orders", 1)] == 1 and got[("orders", 2)] == 0


def test_cancelled_unpaid_and_partly_cancelled_orders(server, clock):
    server.add_order("1", "2026-10-01T08:00:00+00:00", items=[("shipped", "50.00")])
    server.add_order("2", "2026-10-01T09:00:00+00:00", items=[("canceled", "999.00"), ("canceled", "999.00")])
    server.add_order("3", "2026-10-01T10:00:00+00:00", items=[("unpaid", "70.00")])
    server.add_order("4", "2026-10-01T11:00:00+00:00", items=[("canceled", "30.00"), ("delivered", "20.00"), ("delivered", "20.00")])
    got = by_key(run(collect(make(server, clock), START, END)))
    assert got[("orders", 1)] == 2 and got[("cancelled_orders", 1)] == 1 and got[("units_sold", 1)] == 3 and got[("gross_sales", 1)] == 9000


def test_a_returned_item_is_a_refund_of_its_paid_price_and_net_sales_is_gross_less_refunds(server, clock):
    server.add_order("1", "2026-10-02T08:00:00+00:00", items=[("returned", "100.00"), ("delivered", "40.00"), ("shipped_back_success", "10.00")])
    got = by_key(run(collect(make(server, clock), START, END)))
    assert got[("gross_sales", 2)] == 15000 and got[("refunds", 2)] == 11000 and got[("net_sales", 2)] == 4000 and got[("units_sold", 2)] == 3


def test_a_window_with_no_order_writes_counts_of_zero_and_no_money(server, clock):
    got = by_key(run(collect(make(server, clock), START, END)))
    assert {k[0] for k in got} == {"orders", "cancelled_orders", "units_sold"} and set(got.values()) == {0}


def test_the_same_window_read_twice_gives_the_same_points(server, clock):
    for i in range(5):
        server.add_order("10%d" % i, "2026-10-02T0%d:00:00+00:00" % i, items=[("delivered", "%d.50" % (i + 1))])
    first = [(p.metric_key, p.observed_on, p.value_numeric, p.currency) for p in points_of(run(collect(make(server, clock), START, END)))]
    second = [(p.metric_key, p.observed_on, p.value_numeric, p.currency) for p in points_of(run(collect(make(server, clock), START, END)))]
    assert first == second


def test_a_zero_decimal_currency_is_not_multiplied(server, clock):
    server.add_order("1", "2026-10-01T08:00:00+00:00", items=[("delivered", "150000")], currency="VND")
    assert by_key(run(collect(make(server, clock, country="vn"), START, END)))[("gross_sales", 1)] == 150000


# ---------------------------------------------------------------- the requests and the pages

def test_the_country_picks_the_host():
    for country, host in (("sg", "api.lazada.sg"), ("ph", "api.lazada.com.ph"), ("th", "api.lazada.co.th"), ("id", "api.lazada.co.id"), ("my", "api.lazada.com.my"),
                          ("vn", "api.lazada.vn")):
        conn = LazadaConnector(app_key="k123", app_secret="s", country=country, access_token="a", refresh_token="r")
        assert host in repr(conn) and HOSTS[country].endswith("/rest")
    with pytest.raises(ValueError):
        LazadaConnector(app_key="k123", app_secret="s", country="mars", access_token="a", refresh_token="r")


def test_the_list_and_items_queries_are_the_documented_ones(server, clock):
    server.add_order("1001", "2026-10-01T08:00:00+00:00")
    run(collect(make(server, clock), START, END))
    q = calls(server, "/orders/get")[0].query
    assert q["created_after"] == "2026-10-01T00:00:00+00:00" and q["created_before"] == "2026-10-03T23:59:59+00:00"
    assert (q["sort_by"], q["sort_direction"], q["offset"], q["limit"]) == ("created_at", "ASC", "0", "100")
    assert calls(server, "/orders/items/get")[0].query["order_ids"] == "[1001]"


def test_offset_paging_continues_until_the_count_total_is_reached_and_no_order_is_read_twice(server, clock):
    for i in range(7):
        server.add_order("20%d" % i, "2026-10-01T0%d:00:00+00:00" % (i + 1))
    server.page_cap = 3
    pages = run(collect(make(server, clock), START, END))
    assert by_key(pages)[("orders", 1)] == 7
    assert [r.query["offset"] for r in calls(server, "/orders/get")] == ["0", "3", "6"] and len(pages) == 1


def test_items_are_asked_for_in_batches_of_at_most_50(server, clock):
    for i in range(ITEMS_BATCH + 20):
        server.add_order(str(3000 + i), "2026-10-01T00:00:00+00:00")
    assert by_key(run(collect(make(server, clock), START, END)))[("orders", 1)] == ITEMS_BATCH + 20
    assert [len(r.query["order_ids"].split(",")) for r in calls(server, "/orders/items/get")] == [50, 20]


def test_an_order_at_the_end_second_boundary_belongs_to_the_next_window(server, clock):
    server.add_order("1", "2026-10-01T00:00:00+00:00")
    server.add_order("2", "2026-10-04T00:00:00+00:00")
    server.add_order("3", "2026-10-03T23:59:59+00:00")
    got = by_key(run(collect(make(server, clock), START, END)))
    assert sum(v for k, v in got.items() if k[0] == "orders") == 2


# ---------------------------------------------------------------- the tokens

def test_an_illegal_access_token_is_renewed_once_the_call_repeated_and_the_new_pair_handed_on(server, clock):
    server.add_order("1001", "2026-10-01T08:00:00+00:00")
    server.access.clear()
    stored = []
    conn = make(server, clock, on_tokens=stored.append)
    assert by_key(run(collect(conn, START, END)))[("orders", 1)] == 1
    assert conn.refresh_count == 1 and server.refreshes == 1 and stored[0]["refresh_token"] == "refresh-2" and conn.refresh_token_in_use == "refresh-2"
    refresh = calls(server, "/auth/token/refresh")[0]
    assert refresh.query["refresh_token"] == REFRESH and "access_token" not in refresh.query
    assert refresh.query["sign"] == sign(SECRET, "/auth/token/refresh", {k: v for k, v in refresh.query.items() if k != "sign"})


def test_a_token_near_its_known_end_is_renewed_before_the_call(server, clock):
    server.add_order("1001", "2026-10-01T08:00:00+00:00")
    conn = make(server, clock, access_token_expires_at=int(NOW.timestamp()) + 60)
    run(collect(conn, START, END))
    assert conn.refresh_count == 1 and not any(r.query.get("access_token") == ACCESS for r in calls(server, "/orders/get"))
    fresh = make(server, clock, access_token_expires_at=int(NOW.timestamp()) + 86400)
    run(collect(fresh, START, END))
    assert fresh.refresh_count == 0


def test_a_spent_refresh_token_is_auth_revoked_and_the_message_does_not_carry_it(server, clock):
    server.access.clear()
    run(collect(make(server, clock), START, END))
    server.access.clear()
    with pytest.raises(AuthRevoked) as exc:
        run(collect(make(server, clock), START, END))
    assert REFRESH not in str(exc.value)


def test_a_token_that_is_still_refused_after_a_renewal_is_expired_not_looped(server, clock):
    server.access.clear()
    refresh = server._refresh

    def refresh_but_forget(q):
        answer = refresh(q)
        server.access.clear()
        return answer
    server._refresh = refresh_but_forget
    with pytest.raises(AuthExpired):
        run(collect(make(server, clock), START, END))
    assert server.refreshes == 1 and len(calls(server, "/orders/get")) == 2


def test_concurrent_callers_that_hit_an_expired_token_renew_it_once(server, clock):
    import asyncio
    server.access.clear()
    conn = make(server, clock)

    async def go():
        stale = conn._access.reveal()
        await asyncio.gather(*[conn._renew(stale) for _ in range(5)])
        await conn.aclose()
    run(go())
    assert conn.refresh_count == 1 and server.refreshes == 1


# ---------------------------------------------------------------- the limit and the faults

def test_a_429_waits_the_retry_after_header_then_succeeds_and_a_long_wait_is_handed_to_the_runner(server, clock):
    server.faults.append(Fault(429, {}, {"Retry-After": "5"}))
    sleeps = Sleeps()
    run(collect(make(server, clock, sleeps), START, END))
    assert sleeps.calls == [5.0]
    server.faults.append(Fault(429, {}, {"Retry-After": "900"}))
    with pytest.raises(RateLimited) as exc:
        run(collect(make(server, clock, Sleeps()), START, END))
    assert exc.value.retry_after_seconds == 900.0


def test_an_api_call_limit_code_in_a_200_is_retried_with_a_bound(server, clock):
    server.faults += [Fault(200, err("ApiCallLimit"))] * 3
    with pytest.raises(RateLimited):
        run(collect(make(server, clock, max_attempts=3), START, END))
    assert len(calls(server, "/orders/get")) == 3
    server.faults += [Fault(200, err("ApiCallLimit"))]
    run(collect(make(server, clock, max_attempts=3), START, END))                    # positive control: one then success


def test_a_503_and_a_dropped_connection_are_retried(server, clock):
    server.faults += [Fault(503, {}), Fault(0, drop=True)]
    run(collect(make(server, clock), START, END))
    assert len(calls(server, "/orders/get")) == 3


# ---------------------------------------------------------------- errors by code

@pytest.mark.parametrize("code", ["IllegalRefreshToken", "IncompleteSignature", "SellerNotVerified", "AUTH_TYPE_UNSUPPORTED", "InvalidAppKey"])
def test_codes_that_need_a_person_are_auth_revoked_and_not_retried(server, clock, code):
    server.faults.append(Fault(200, err(code)))
    with pytest.raises(AuthRevoked):
        run(collect(make(server, clock), START, END))
    assert len(calls(server, "/orders/get")) == 1


@pytest.mark.parametrize("code", ["17", "19", "14", "36", "E006", "weird"])
def test_a_parameter_or_unknown_error_is_a_broken_request_and_not_retried(server, clock, code):
    server.faults.append(Fault(200, err(code)))
    with pytest.raises(UpstreamBroken):
        run(collect(make(server, clock), START, END))
    assert len(calls(server, "/orders/get")) == 1


@pytest.mark.parametrize("payload", [{"code": "0", "data": {}}, {"code": "0", "data": {"orders": {}}}, {"code": "0"}, [], {"code": "0", "data": {"orders": [], "countTotal": "x"}}])
def test_a_list_answer_without_the_documented_shape_is_refused(server, clock, payload):
    server.faults.append(Fault(200, payload))
    with pytest.raises(UpstreamBroken):
        run(collect(make(server, clock), START, END))


def test_an_answer_that_is_not_json_is_refused(server, clock):
    server.faults.append(Fault(200, b"<html>"))
    with pytest.raises(UpstreamBroken):
        run(collect(make(server, clock), START, END))


def test_an_order_repeated_across_pages_is_refused_and_a_listing_that_never_ends_is_stopped(server, clock):
    row = {"order_id": "1", "created_at": "2026-10-01T08:00:00+00:00"}
    server.faults.append(Fault(200, {"code": "0", "data": {"count": "1", "countTotal": "2", "orders": [row]}}))
    server.faults.append(Fault(200, {"code": "0", "data": {"count": "1", "countTotal": "2", "orders": [row]}}))
    with pytest.raises(UpstreamBroken, match="twice"):
        run(collect(make(server, clock), START, END))
    page = lambda n: {"code": "0", "data": {"count": "1", "countTotal": "999999", "orders": [{"order_id": str(n), "created_at": "2026-10-01T08:00:00+00:00"}]}}  # noqa: E731
    server.faults += [Fault(200, page(n)) for n in range(MAX_PAGES + 1)]
    with pytest.raises(UpstreamBroken, match="pages"):
        run(collect(make(server, clock), START, END))


def test_an_items_answer_that_misses_an_order_is_refused(server, clock):
    server.add_order("1", "2026-10-01T08:00:00+00:00")
    server.add_order("2", "2026-10-01T09:00:00+00:00")
    run(collect(make(server, clock), START, END))                                    # positive control
    real = server._items
    server._items = lambda q: (200, {}, {"code": "0", "data": [{"order_id": "1", "order_items": [{"status": "shipped", "paid_price": "1.00", "currency": "PHP"}]}]})
    with pytest.raises(UpstreamBroken, match="exactly"):
        run(collect(make(server, clock), START, END))
    server._items = real


# ---------------------------------------------------------------- what is refused in an order

def one_order(server, created="2026-10-01T08:00:00+00:00", items=None):
    server.orders.clear()
    server.add_order("1", created)
    if items is not None:
        server.orders[0]["_items"] = items


GOOD = {"status": "delivered", "paid_price": "5.00", "currency": "PHP"}


@pytest.mark.parametrize("items", [
    [], "nope", [5], [{**GOOD, "status": ""}], [{**GOOD, "status": None}], [{**GOOD, "currency": "php"}], [{**GOOD, "currency": None}],
    [{**GOOD, "paid_price": "five"}], [{**GOOD, "paid_price": "-5.00"}], [GOOD, {**GOOD, "currency": "SGD"}]])
def test_a_malformed_item_list_is_refused_and_the_same_order_well_formed_is_read(server, clock, items):
    one_order(server)
    run(collect(make(server, clock), START, END))                                    # positive control
    one_order(server, items=items)
    with pytest.raises(UpstreamBroken):
        run(collect(make(server, clock), START, END))


@pytest.mark.parametrize("created", ["yesterday", "2026-10-01T08:00:00", "2026-09-01T08:00:00+00:00"])
def test_a_malformed_or_out_of_window_created_at_is_refused(server, clock, created):
    server.faults.append(Fault(200, {"code": "0", "data": {"count": "1", "countTotal": "1", "orders": [{"order_id": "1", "created_at": created}]}}))
    server.add_order("1", "2026-10-01T08:00:00+00:00")
    with pytest.raises(UpstreamBroken):
        run(collect(make(server, clock), START, END))


def test_two_currencies_in_one_window_are_refused(server, clock):
    server.add_order("1", "2026-10-01T08:00:00+00:00", currency="PHP")
    server.add_order("2", "2026-10-01T09:00:00+00:00", currency="PHP")
    run(collect(make(server, clock), START, END))                                    # positive control
    server.add_order("3", "2026-10-01T10:00:00+00:00", currency="SGD")
    with pytest.raises(UpstreamBroken, match="two currencies"):
        run(collect(make(server, clock), START, END))


# ---------------------------------------------------------------- secrets, verify, construction, the registry

def test_an_empty_window_and_a_cursor_are_refused(server, clock):
    with pytest.raises(ValueError):
        run(collect(make(server, clock), START, START))
    with pytest.raises(ValueError, match="cursor"):
        run(collect(make(server, clock), START, END, cursor="x"))


def test_no_secret_reaches_a_message_or_a_repr(server, clock):
    conn = make(server, clock, app_secret="wrong-secret-xyz")
    with pytest.raises(AuthRevoked) as exc:
        run(collect(conn, START, END))
    for text in (str(exc.value), repr(conn), repr(make(server, clock))):
        assert SECRET not in text and ACCESS not in text and REFRESH not in text and "wrong-secret-xyz" not in text
    server.faults.append(Fault(200, err("17", "leaked %s" % ACCESS)))
    with pytest.raises(UpstreamBroken) as exc2:
        run(collect(make(server, clock), START, END))
    assert ACCESS not in str(exc2.value)


def test_verify_makes_one_signed_call_and_names_the_seller_and_a_suspended_seller_is_refused(server, clock):
    conn = make(server, clock)
    assert "stand-in shop" in run(conn.verify()) and len(calls(server, "/seller/get")) == 1
    run(conn.aclose())
    server.seller_status = "SUSPENDED"
    with pytest.raises(ProtectedDataDenied):
        run(make(server, clock).verify())


@pytest.mark.parametrize("kw", [{"app_key": ""}, {"app_key": "a b"}, {"app_secret": " "}, {"access_token": ""}, {"refresh_token": ""}, {"country": ""}])
def test_construction_refuses_what_cannot_work(kw):
    good = dict(app_key="k123", app_secret="s", country="ph", access_token="a", refresh_token="r")
    LazadaConnector(**good)
    with pytest.raises(ValueError):
        LazadaConnector(**{**good, **kw})


def test_from_env_reads_the_documented_variables_and_names_what_is_missing():
    env = {"LAZADA_APP_KEY": "k123", "LAZADA_APP_SECRET": "s", "LAZADA_COUNTRY": "sg", "LAZADA_ACCESS_TOKEN": "a", "LAZADA_REFRESH_TOKEN": "r"}
    assert "api.lazada.sg" in repr(LazadaConnector.from_env(env))
    with pytest.raises(ValueError, match="LAZADA_REFRESH_TOKEN"):
        LazadaConnector.from_env({k: v for k, v in env.items() if k != "LAZADA_REFRESH_TOKEN"})


def test_the_registry_describes_the_platform_and_redacts_the_secrets():
    spec = registry.get("lazada")
    assert spec.supported_metrics == frozenset({"orders", "cancelled_orders", "units_sold", "gross_sales", "refunds", "net_sales"})
    creds = {"app_key": "k123", "app_secret": "s", "country": "ph", "access_token": "a", "refresh_token": "r"}
    assert registry.redact("lazada", creds) == {"app_key": "k123", "app_secret": "***", "country": "ph", "access_token": "***", "refresh_token": "***"}
    with pytest.raises(ValueError):
        registry.build("lazada", app_key="k123")
    assert isinstance(registry.build("lazada", **creds), LazadaConnector)


# ---------------------------------------------------------------- the property test

STATUS_POOL = ["shipped", "delivered", "ready_to_ship", "pending", "canceled", "unpaid", "returned", "shipped_back_success", "failed", "topack"]


def minor(amount, currency):
    return int((Decimal(amount) * (1 if currency == "VND" else 100)).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def oracle(orders, lo, hi):
    """The expected figures worked out from the stored orders alone: no HTTP, no paging, no token."""
    days: dict = {}
    currencies = set()
    for o in orders:
        placed = datetime.fromisoformat(o["created_at"]).astimezone(timezone.utc)
        if not lo <= placed < hi:
            continue
        statuses = [i["status"] for i in o["_items"]]
        row = days.setdefault(placed.date(), [0, 0, 0, 0, 0])
        if all(s == "canceled" for s in statuses):
            row[1] += 1
            continue
        live = [i for i in o["_items"] if i["status"] not in ("canceled", "unpaid")]
        for i in live:
            currencies.add(i["currency"])
        if all(s == "unpaid" for s in statuses):
            continue
        row[0] += 1
        row[2] += len(live)
        row[3] += sum(minor(i["paid_price"], i["currency"]) for i in live)
        row[4] += sum(minor(i["paid_price"], i["currency"]) for i in live if i["status"] in ("returned", "shipped_back_success"))
    return days, currencies


@pytest.mark.parametrize("seed", range(60))
def test_random_worlds_match_the_oracle_under_paging_batches_faults_and_token_expiry(seed):
    rng = random.Random(seed)
    clock = Clock()
    with FakeLazada(app_key=APP_KEY, app_secret=SECRET, access_token=ACCESS, refresh_token=REFRESH, now=clock) as fake:
        fake.page_cap = rng.choice([1, 2, 3, 7, 100])
        days = rng.randint(1, 6)
        start = date(2026, 9, 20) + timedelta(days=rng.randint(0, 5))
        end = start + timedelta(days=days)
        lo = datetime(start.year, start.month, start.day, tzinfo=timezone.utc)
        hi = datetime(end.year, end.month, end.day, tzinfo=timezone.utc)
        currency = rng.choice(["PHP", "SGD", "VND"])
        for i in range(rng.randint(0, 130)):
            at = lo + timedelta(days=rng.randint(-1, days), seconds=rng.choice([0, 0, 1, 3599, 43200, 86399]))
            offset = rng.choice([0, 8, 7, -5])
            local = at.astimezone(timezone(timedelta(hours=offset)))
            items = [(rng.choice(STATUS_POOL), ("%d.%02d" % (rng.randint(0, 500), rng.choice([0, 5, 10, 99])) if currency != "VND" else "%d" % rng.randint(0, 90000)))
                     for _ in range(rng.randint(1, 4))]
            fake.add_order(str(5000 + i), local.isoformat(), items=items, currency=currency)
        for _ in range(rng.randint(0, 3)):
            fake.faults.append(rng.choice([Fault(503, {}), Fault(0, drop=True), Fault(429, {}, {"Retry-After": "2"}), Fault(200, err("ApiCallLimit"))]))
        conn = LazadaConnector(app_key=APP_KEY, app_secret=SECRET, country="ph", access_token=ACCESS, refresh_token=REFRESH, base_url=fake.url, auth_url=fake.url,
                               client=client(), clock=clock, retrier=retrier(Sleeps(), max_attempts=6))

        async def sync():
            out = []
            async for page in conn.fetch(window_start=start, window_end=end):
                out.append(page)
            if rng.random() < 0.5:
                clock.moment += timedelta(days=rng.choice([1, 8]))                              # the next sync may find the access token ended
            async for page in conn.fetch(window_start=start, window_end=end):
                out.append(page)
            await conn.aclose()
            return out
        pages = run(sync())
        expected, currencies = oracle(fake.orders, lo, hi)
        for got in (points_of(pages[:1]), points_of(pages[1:])):
            seen = {(p.metric_key, p.observed_on): p for p in got}
            d = start
            while d < end:
                orders, cancelled, units, gross, refunds = expected.get(d, [0, 0, 0, 0, 0])
                assert seen[("orders", d)].value_numeric == orders and seen[("cancelled_orders", d)].value_numeric == cancelled, (seed, d)
                assert seen[("units_sold", d)].value_numeric == units, (seed, d)
                if currencies:
                    assert seen[("gross_sales", d)].value_numeric == gross and seen[("refunds", d)].value_numeric == refunds, (seed, d)
                    assert seen[("net_sales", d)].value_numeric == gross - refunds, (seed, d)
                else:
                    assert ("gross_sales", d) not in seen
                d += timedelta(days=1)
        for r in [r for r in fake.requests if r.path == "/orders/items/get"]:
            assert len(r.query["order_ids"].split(",")) <= 50
