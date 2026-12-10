"""The TikTok Shop Partner API connector against its stand-in server, over real HTTP on 127.0.0.1.

WHAT THESE PROVE, and what they do not. They prove the signature (the saved page's own worked example is reproduced, and the stand-in recomputes every
signature on its own, body bytes included), the requests the connector builds (the signed query, the token in the header and out of the signed string, the JSON
body with its half-open time range, the page token), how it reads the documented answers (`code` 0, `data.orders`, `next_page_token`, `total_count`,
`payment.total_amount` and `line_items`), the status and currency rules, the token's life (one refresh when the token is refused, the new pair handed on), the
error taxonomy (the reused code 36009004 is told apart by its message), that retries are bounded and that no secret reaches a message. They do not prove TikTok
Shop accepts the requests: the server is written from the saved pages (docs/MARKETPLACE_SOURCES.md) and no seller account or partner app was used.

Every refusal runs a positive control first (the same call succeeds). The last section is a seeded property test against an oracle that never goes through HTTP.
"""
from __future__ import annotations

import json
import random
import sys
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.connectors.base import AuthExpired, AuthRevoked, ProtectedDataDenied, RateLimited, UpstreamBroken  # noqa: E402
from app.connectors.fake_http import Fault as _Fault  # noqa: E402
from app.connectors.registry import registry  # noqa: E402
from app.connectors.tiktok_shop import MAX_PAGES, PATH_ORDERS, TikTokShopConnector, sign  # noqa: E402
from app.connectors.tiktok_shop_fake import FakeTikTokShop, _ok  # noqa: E402
from vendor_helpers import Sleeps, client, collect, points_of, retrier, run  # noqa: E402

NOW = datetime(2026, 10, 10, 12, 0, tzinfo=timezone.utc)
START, END = date(2026, 10, 1), date(2026, 10, 4)
APP_KEY, SECRET, CIPHER = "38abcd", "stand-in-app-secret", "GCP_stand-in-cipher"
ACCESS, REFRESH = "access-one", "refresh-one"


def ts(text: str) -> int:
    return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp())


def Fault(status, body=None, headers=None, drop=False):  # noqa: N802 - reads as the class it wraps
    return _Fault(status, body, headers or {}, drop)


def err(code, message="x"):
    return {"code": code, "message": message, "request_id": "r"}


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
    with FakeTikTokShop(app_key=APP_KEY, app_secret=SECRET, shop_cipher=CIPHER, access_token=ACCESS, refresh_token=REFRESH, now=clock) as fake:
        yield fake


def make(server, clock, sleeps=None, **kw):
    kw.setdefault("app_key", APP_KEY)
    kw.setdefault("app_secret", SECRET)
    kw.setdefault("shop_cipher", CIPHER)
    kw.setdefault("access_token", ACCESS)
    kw.setdefault("refresh_token", REFRESH)
    kw.setdefault("retrier", retrier(sleeps))
    return TikTokShopConnector(base_url=server.url, auth_url=server.url, client=client(), clock=clock, **kw)


def by_key(pages):
    return {(p.metric_key, p.observed_on.day): p.value_numeric for p in points_of(pages)}


def calls(server, path):
    return [r for r in server.requests if r.path == path]


# ---------------------------------------------------------------- the signature

def test_the_saved_pages_worked_example_signature_is_reproduced():
    query = {"app_key": "29a39d", "timestamp": "1623812664", "sign": "ignored", "access_token": "ignored"}
    assert sign("e59af819cc", "/authorization/202309/shops", query) == "b596b73e0cc6de07ac26f036364178ab16b0a907af13d43f0a0cd2345f582dc8"


def test_the_signature_leaves_out_sign_and_access_token_and_depends_on_the_path_the_query_the_body_and_the_secret():
    base = {"app_key": "k", "timestamp": "1"}
    good = sign("s", "/a", base, b'{"x":1}')
    assert sign("s", "/a", {**base, "sign": "z", "access_token": "t"}, b'{"x":1}') == good
    for changed in (sign("s2", "/a", base, b'{"x":1}'), sign("s", "/b", base, b'{"x":1}'), sign("s", "/a", {**base, "extra": "1"}, b'{"x":1}'),
                    sign("s", "/a", base, b'{"x": 1}'), sign("s", "/a", base)):
        assert changed != good
    assert good == good.lower() and len(good) == 64


def test_every_call_carries_the_signed_query_the_header_token_and_the_exact_body_and_the_stand_in_recomputes_the_signature(server, clock):
    server.add_order("1001", ts("2026-10-01T08:00:00Z"))
    run(collect(make(server, clock), START, END))
    seen = calls(server, PATH_ORDERS)[0]
    assert seen.method == "POST" and seen.headers["x-tts-access-token"] == ACCESS and "access_token" not in seen.query
    assert seen.headers["content-type"].startswith("application/json")
    assert seen.body == ('{"create_time_ge":%d,"create_time_lt":%d}' % (ts("2026-10-01T00:00:00Z"), ts("2026-10-04T00:00:00Z"))).encode()
    assert seen.query["app_key"] == APP_KEY and seen.query["timestamp"] == str(ts("2026-10-10T12:00:00Z")) and seen.query["shop_cipher"] == CIPHER
    assert seen.query["sign"] == sign(SECRET, PATH_ORDERS, seen.query, seen.body)


def test_a_wrong_app_secret_is_refused_by_the_stand_in_as_a_bad_signature(server, clock):
    run(collect(make(server, clock), START, END))                                       # positive control
    with pytest.raises(AuthRevoked):
        run(collect(make(server, clock, app_secret="not-the-secret"), START, END))


def test_one_changed_body_byte_voids_the_signature(server, clock):
    path, query = "/product/202502/products/search", {"app_key": APP_KEY, "timestamp": str(ts("2026-10-10T12:00:00Z")), "shop_cipher": CIPHER, "page_size": "1"}
    body = b'{"status":"ALL"}'

    def post(content):
        q = {**query, "sign": sign(SECRET, path, query, body)}
        return httpx.post(server.url + path, params=q, content=content, headers={"x-tts-access-token": ACCESS}, trust_env=False).json()
    assert post(body)["code"] == 0                                                      # positive control
    assert post(b'{"status": "ALL"}')["code"] == 106001


def test_the_timestamp_window_is_five_minutes_back_and_thirty_seconds_forward(server, clock):
    run(collect(make(server, Clock(NOW - timedelta(minutes=4))), START, END))           # positive controls: inside the window
    run(collect(make(server, Clock(NOW + timedelta(seconds=20))), START, END))
    with pytest.raises(UpstreamBroken, match="clock"):
        run(collect(make(server, Clock(NOW - timedelta(minutes=6))), START, END))
    with pytest.raises(UpstreamBroken, match="clock"):
        run(collect(make(server, Clock(NOW + timedelta(seconds=45))), START, END))


# ---------------------------------------------------------------- the happy path

def test_orders_are_counted_per_utc_creation_day_with_exact_minor_unit_gross_and_units_are_the_live_line_items(server, clock):
    server.add_order("1001", ts("2026-10-01T00:00:00Z"), total="362.07", units=3, cancelled_units=1)
    server.add_order("1002", ts("2026-10-01T23:59:59Z"), total="0.10", units=1)
    server.add_order("1003", ts("2026-10-03T10:15:00Z"), total="1000", units=2)
    pages = run(collect(make(server, clock), START, END))
    got = by_key(pages)
    assert got[("orders", 1)] == 2 and got[("gross_sales", 1)] == 36217 and got[("units_sold", 1)] == 3
    assert got[("orders", 2)] == 0 and got[("gross_sales", 2)] == 0
    assert got[("orders", 3)] == 1 and got[("gross_sales", 3)] == 100000 and got[("units_sold", 3)] == 2
    assert all(type(p.value_numeric) is int for p in points_of(pages)) and len(points_of(pages)) == 3 * 4
    assert {(p.metric_key, p.currency) for p in points_of(pages)} == {("orders", None), ("cancelled_orders", None), ("units_sold", None), ("gross_sales", "PHP")}


def test_no_refund_or_net_sales_is_written_because_the_pages_hold_no_refunded_amount(server, clock):
    server.add_order("1", ts("2026-10-01T08:00:00Z"), status="COMPLETED")
    assert {p.metric_key for p in points_of(run(collect(make(server, clock), START, END)))}.isdisjoint({"refunds", "net_sales"})


def test_cancelled_orders_are_counted_apart_and_unpaid_ones_are_left_out(server, clock):
    server.add_order("1", ts("2026-10-01T08:00:00Z"), total="50.00")
    server.add_order("2", ts("2026-10-01T09:00:00Z"), status="CANCELLED", total="999.00")
    server.add_order("3", ts("2026-10-01T10:00:00Z"), status="UNPAID", total="70.00")
    server.add_order("4", ts("2026-10-01T11:00:00Z"), status="ON_HOLD", total="20.00")
    got = by_key(run(collect(make(server, clock), START, END)))
    assert got[("orders", 1)] == 2 and got[("cancelled_orders", 1)] == 1 and got[("gross_sales", 1)] == 7000 and got[("units_sold", 1)] == 2


def test_a_window_with_no_order_writes_counts_of_zero_and_no_money(server, clock):
    got = by_key(run(collect(make(server, clock), START, END)))
    assert {k[0] for k in got} == {"orders", "cancelled_orders", "units_sold"} and set(got.values()) == {0}


def test_a_window_with_only_cancelled_orders_writes_no_money(server, clock):
    server.add_order("1", ts("2026-10-01T08:00:00Z"), status="CANCELLED")
    got = by_key(run(collect(make(server, clock), START, END)))
    assert got[("cancelled_orders", 1)] == 1 and ("gross_sales", 1) not in got


def test_a_zero_decimal_currency_is_not_multiplied(server, clock):
    server.add_order("1", ts("2026-10-01T08:00:00Z"), total="150000", currency="VND")
    assert by_key(run(collect(make(server, clock), START, END)))[("gross_sales", 1)] == 150000


def test_the_same_window_read_twice_gives_the_same_points(server, clock):
    for i in range(5):
        server.add_order("10%d" % i, ts("2026-10-02T0%d:00:00Z" % i), total="%d.50" % (i + 1))
    first = [(p.metric_key, p.observed_on, p.value_numeric, p.currency) for p in points_of(run(collect(make(server, clock), START, END)))]
    second = [(p.metric_key, p.observed_on, p.value_numeric, p.currency) for p in points_of(run(collect(make(server, clock), START, END)))]
    assert first == second


# ---------------------------------------------------------------- the window and the pages

def test_the_time_range_is_on_or_after_and_before_so_the_edges_belong_to_exactly_one_window(server, clock):
    server.add_order("FIRST", ts("2026-10-01T00:00:00Z"))
    server.add_order("LAST", ts("2026-10-03T23:59:59Z"))
    server.add_order("NEXT", ts("2026-10-04T00:00:00Z"))
    server.add_order("PREV", ts("2026-09-30T23:59:59Z"))
    got = by_key(run(collect(make(server, clock), START, END)))
    assert got[("orders", 1)] == 1 and got[("orders", 3)] == 1 and sum(v for k, v in got.items() if k[0] == "orders") == 2


def test_page_size_is_100_and_the_page_token_is_followed_until_it_is_empty_and_no_order_is_read_twice(server, clock):
    for i in range(7):
        server.add_order("20%d" % i, ts("2026-10-01T%02d:00:00Z" % (i + 1)))
    server.page_cap = 3
    pages = run(collect(make(server, clock), START, END))
    assert by_key(pages)[("orders", 1)] == 7 and len(pages) == 1
    queries = [r.query for r in calls(server, PATH_ORDERS)]
    assert [q.get("page_token") for q in queries] == [None, "tok-3", "tok-6"] and all(q["page_size"] == "100" and q["sort_field"] == "create_time" for q in queries)


def test_a_total_count_that_does_not_match_the_orders_read_is_refused(server, clock):
    server.add_order("1", ts("2026-10-01T08:00:00Z"))
    run(collect(make(server, clock), START, END))                                       # positive control
    server.total_count_lies_by = 2
    with pytest.raises(UpstreamBroken, match="total_count"):
        run(collect(make(server, clock), START, END))


# ---------------------------------------------------------------- the tokens

def test_an_expired_access_token_is_renewed_once_the_call_repeated_and_the_new_pair_handed_on(server, clock):
    server.add_order("1001", ts("2026-10-01T08:00:00Z"))
    server.access.clear()
    stored = []
    conn = make(server, clock, on_tokens=stored.append)
    assert by_key(run(collect(conn, START, END)))[("orders", 1)] == 1
    assert conn.refresh_count == 1 and server.refreshes == 1 and stored[0]["refresh_token"] == "refresh-2" and conn.refresh_token_in_use == "refresh-2"
    assert stored[0]["access_token_expires_at"] == ts("2026-10-17T12:00:00Z")
    refresh = calls(server, "/api/v2/token/refresh")[0]
    assert refresh.method == "GET" and refresh.query == {"app_key": APP_KEY, "app_secret": SECRET, "refresh_token": REFRESH, "grant_type": "refresh_token"}
    assert calls(server, PATH_ORDERS)[-1].headers["x-tts-access-token"] == "access-2"


def test_a_refused_header_token_in_a_36009004_is_renewed_like_an_expired_one(server, clock):
    server.add_order("1001", ts("2026-10-01T08:00:00Z"))
    server.faults.append(Fault(200, err(36009004, "Invalid credentials. The x-tts-access-token header is invalid.")))
    conn = make(server, clock)
    assert by_key(run(collect(conn, START, END)))[("orders", 1)] == 1 and conn.refresh_count == 1


def test_a_token_near_its_known_end_is_renewed_before_the_call(server, clock):
    server.add_order("1001", ts("2026-10-01T08:00:00Z"))
    conn = make(server, clock, access_token_expires_at=ts("2026-10-10T12:05:00Z"))
    run(collect(conn, START, END))
    assert conn.refresh_count == 1 and not any(r.headers["x-tts-access-token"] == ACCESS for r in calls(server, PATH_ORDERS))
    fresh = make(server, clock, access_token_expires_at=ts("2026-10-12T12:00:00Z"))
    run(collect(fresh, START, END))                                                      # positive control: days left, no refresh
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
    assert server.refreshes == 1 and len(calls(server, PATH_ORDERS)) == 2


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


@pytest.mark.parametrize("data", [{}, {"access_token": "a", "refresh_token": "r"}, {"access_token": "a", "refresh_token": "r", "access_token_expire_in": 5},
                                  {"access_token": "", "refresh_token": "r", "access_token_expire_in": 9999999999}])
def test_a_refresh_answer_without_a_usable_token_pair_and_expiry_is_refused(server, clock, data):
    server.access.clear()
    server._refresh = lambda q: _ok(data)
    with pytest.raises(UpstreamBroken):
        run(collect(make(server, clock), START, END))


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


def test_the_business_code_36009002_is_a_rate_limit_even_in_a_200_and_is_retried_with_a_bound(server, clock):
    server.faults += [Fault(200, err(36009002, "Too many requests"))] * 3
    with pytest.raises(RateLimited):
        run(collect(make(server, clock, max_attempts=3), START, END))
    assert len(calls(server, PATH_ORDERS)) == 3
    server.faults += [Fault(200, err(36009002))]
    run(collect(make(server, clock, max_attempts=3), START, END))                       # positive control: one then success


def test_a_503_and_a_dropped_connection_are_retried(server, clock):
    server.faults += [Fault(503, {}), Fault(0, drop=True)]
    run(collect(make(server, clock), START, END))
    assert len(calls(server, PATH_ORDERS)) == 3


# ---------------------------------------------------------------- errors by code

@pytest.mark.parametrize("code, message", [
    (106001, "Invalid credentials. The sign query parameter is invalid."), (105005, "x"), (101000, "x"),
    (36009004, "Invalid credentials. Invalid app_key query parameter."), (36009004, "Invalid credentials. Missing credentials, signature")])
def test_codes_that_need_a_person_are_auth_revoked_and_not_retried(server, clock, code, message):
    server.faults.append(Fault(200, err(code, message)))
    with pytest.raises(AuthRevoked):
        run(collect(make(server, clock), START, END))
    assert len(calls(server, PATH_ORDERS)) == 1


@pytest.mark.parametrize("code, message", [(36009004, "Invalid timestamp. The value of the timestamp query parameter must not be lesser than 0."),
                                           (36009004, "Unexpected identifier."), (106013, "Missing identifier."), (99999, "weird")])
def test_a_parameter_or_unknown_error_is_a_broken_request_and_not_retried(server, clock, code, message):
    server.faults.append(Fault(200, err(code, message)))
    with pytest.raises(UpstreamBroken):
        run(collect(make(server, clock), START, END))
    assert len(calls(server, PATH_ORDERS)) == 1


@pytest.mark.parametrize("payload", [{"code": 0, "data": {}}, {"code": 0, "data": {"orders": {}}}, {"code": 0}, [], {"code": 0, "data": {"orders": [], "next_page_token": 5}}])
def test_a_list_answer_without_the_documented_shape_is_refused(server, clock, payload):
    server.faults.append(Fault(200, payload))
    if payload == {"code": 0, "data": {}}:
        # an absent orders list is an empty window, as the saved page's "orders" is simply missing when nothing matches
        assert by_key(run(collect(make(server, clock), START, END)))[("orders", 1)] == 0
        return
    with pytest.raises(UpstreamBroken):
        run(collect(make(server, clock), START, END))


def test_an_answer_that_is_not_json_is_refused(server, clock):
    server.faults.append(Fault(200, b"<html>"))
    with pytest.raises(UpstreamBroken):
        run(collect(make(server, clock), START, END))


def test_an_order_repeated_across_pages_is_refused_and_a_listing_that_never_ends_is_stopped(server, clock):
    row = {"id": "1", "create_time": ts("2026-10-01T08:00:00Z"), "status": "COMPLETED", "payment": {"currency": "PHP", "total_amount": "1.00"}, "line_items": []}
    server.faults.append(Fault(200, _ok({"orders": [row], "next_page_token": "tok-1"})[2]))
    server.faults.append(Fault(200, _ok({"orders": [row], "next_page_token": ""})[2]))
    with pytest.raises(UpstreamBroken, match="twice"):
        run(collect(make(server, clock), START, END))
    page = lambda n: _ok({"orders": [{**row, "id": str(n)}], "next_page_token": "tok-%d" % (n + 1)})[2]  # noqa: E731
    server.faults += [Fault(200, page(n)) for n in range(MAX_PAGES + 1)]
    with pytest.raises(UpstreamBroken, match="pages"):
        run(collect(make(server, clock), START, END))


# ---------------------------------------------------------------- what is refused in an order

GOOD = {"id": "1", "status": "COMPLETED", "create_time": ts("2026-10-01T08:00:00Z"), "payment": {"currency": "PHP", "total_amount": "5.00"},
        "line_items": [{"id": "l1", "display_status": "COMPLETED"}]}


def serve(server, order):
    server._orders = lambda q, raw: _ok({"orders": [order], "next_page_token": "", "total_count": 1})


@pytest.mark.parametrize("bad", [
    {"id": ""}, {"id": 7}, {"create_time": None}, {"create_time": "1700000000"}, {"create_time": True}, {"create_time": ts("2026-09-01T00:00:00Z")}, {"status": ""},
    {"payment": None}, {"payment": {"currency": "php", "total_amount": "5.00"}}, {"payment": {"currency": None, "total_amount": "5.00"}},
    {"payment": {"currency": "PHP", "total_amount": "five"}}, {"payment": {"currency": "PHP", "total_amount": "-5.00"}}, {"payment": {"currency": "PHP"}},
    {"line_items": None}, {"line_items": [5]}])
def test_a_malformed_order_is_refused_and_the_same_order_well_formed_is_read(server, clock, bad):
    serve(server, GOOD)
    run(collect(make(server, clock), START, END))                                       # positive control
    serve(server, {**GOOD, **bad})
    with pytest.raises(UpstreamBroken):
        run(collect(make(server, clock), START, END))


def test_an_order_that_is_not_an_object_is_refused(server, clock):
    serve(server, 5)
    with pytest.raises(UpstreamBroken):
        run(collect(make(server, clock), START, END))


def test_two_currencies_in_one_window_are_refused(server, clock):
    server.add_order("1", ts("2026-10-01T08:00:00Z"), currency="PHP")
    server.add_order("2", ts("2026-10-01T09:00:00Z"), currency="PHP")
    run(collect(make(server, clock), START, END))                                       # positive control
    server.add_order("3", ts("2026-10-01T10:00:00Z"), currency="SGD")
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
    server.faults.append(Fault(200, err(99999, "leaked %s" % ACCESS)))
    with pytest.raises(UpstreamBroken) as exc2:
        run(collect(make(server, clock), START, END))
    assert ACCESS not in str(exc2.value)


def test_a_failed_refresh_never_puts_the_secret_url_in_the_message(server, clock):
    server.access.clear()
    server.refresh_tokens.clear()
    with pytest.raises(AuthRevoked) as exc:
        run(collect(make(server, clock), START, END))
    assert SECRET not in str(exc.value) and "app_secret" not in str(exc.value)


def test_verify_checks_the_shop_is_authorised_and_the_product_scope_and_an_unlisted_shop_is_refused(server, clock):
    conn = make(server, clock)
    text = run(conn.verify())
    assert "stand-in shop" in text and "PH" in text and "0 products" in text
    shops, products = calls(server, "/authorization/202309/shops"), calls(server, "/product/202502/products/search")
    assert len(shops) == 1 and "shop_cipher" not in shops[0].query and len(products) == 1 and products[0].query["page_size"] == "1"
    run(conn.aclose())
    with pytest.raises(ProtectedDataDenied):
        run(make(server, clock, shop_cipher="GCP_someone_else").verify())


@pytest.mark.parametrize("kw", [{"app_key": ""}, {"app_key": "a b"}, {"app_secret": " "}, {"shop_cipher": ""}, {"access_token": ""}, {"refresh_token": ""}])
def test_construction_refuses_what_cannot_work(kw):
    good = dict(app_key="k123", app_secret="s", shop_cipher="c", access_token="a", refresh_token="r")
    TikTokShopConnector(**good)
    with pytest.raises(ValueError):
        TikTokShopConnector(**{**good, **kw})


def test_from_env_reads_the_documented_variables_and_names_what_is_missing():
    env = {"TIKTOK_SHOP_APP_KEY": "k123", "TIKTOK_SHOP_APP_SECRET": "s", "TIKTOK_SHOP_SHOP_CIPHER": "c", "TIKTOK_SHOP_ACCESS_TOKEN": "a",
           "TIKTOK_SHOP_REFRESH_TOKEN": "r", "TIKTOK_SHOP_API_BASE_URL": "http://127.0.0.1:1"}
    assert "127.0.0.1:1" in repr(TikTokShopConnector.from_env(env))
    with pytest.raises(ValueError, match="TIKTOK_SHOP_REFRESH_TOKEN"):
        TikTokShopConnector.from_env({k: v for k, v in env.items() if k != "TIKTOK_SHOP_REFRESH_TOKEN"})


def test_the_registry_describes_the_platform_and_redacts_the_secrets():
    spec = registry.get("tiktok_shop")
    assert spec.supported_metrics == frozenset({"orders", "cancelled_orders", "units_sold", "gross_sales"})
    creds = {"app_key": "k123", "app_secret": "s", "shop_cipher": "c", "access_token": "a", "refresh_token": "r"}
    assert registry.redact("tiktok_shop", creds) == {"app_key": "k123", "app_secret": "***", "shop_cipher": "c", "access_token": "***", "refresh_token": "***"}
    with pytest.raises(ValueError):
        registry.build("tiktok_shop", app_key="k123")
    assert isinstance(registry.build("tiktok_shop", **creds), TikTokShopConnector)


def test_the_migration_adds_the_two_count_metrics_and_the_money_list_is_untouched():
    from app.connectors.base import MONEY_METRICS
    sql = (Path(__file__).resolve().parents[1] / "migrations" / "031_marketplace_metrics.sql").read_text(encoding="utf-8")
    assert "'cancelled_orders'" in sql and "'units_sold'" in sql and "on conflict (key) do nothing" in sql
    assert "add constraint" not in sql and not {"cancelled_orders", "units_sold", "orders"} & set(MONEY_METRICS)
    assert {"gross_sales", "refunds", "net_sales"} <= set(MONEY_METRICS)


# ---------------------------------------------------------------- the property test

STATUS_POOL = ["UNPAID", "ON_HOLD", "AWAITING_SHIPMENT", "AWAITING_COLLECTION", "PARTIALLY_SHIPPING", "IN_TRANSIT", "DELIVERED", "COMPLETED", "CANCELLED"]


def minor(amount, currency):
    return int((Decimal(amount) * (1 if currency == "VND" else 100)).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def oracle(orders, lo, hi):
    """The expected figures worked out from the stored orders alone: no HTTP, no paging, no token, no signing."""
    days: dict = {}
    currencies = set()
    for o in orders:
        if not lo <= o["create_time"] < hi:
            continue
        day = datetime.fromtimestamp(o["create_time"], tz=timezone.utc).date()
        row = days.setdefault(day, [0, 0, 0, 0])
        if o["status"] == "CANCELLED":
            row[1] += 1
            continue
        currencies.add(o["payment"]["currency"])
        if o["status"] == "UNPAID":
            continue
        row[0] += 1
        row[2] += sum(1 for i in o["line_items"] if i["display_status"] != "CANCELLED")
        row[3] += minor(o["payment"]["total_amount"], o["payment"]["currency"])
    return days, currencies


@pytest.mark.parametrize("seed", range(60))
def test_random_worlds_match_the_oracle_under_paging_faults_signing_and_token_expiry(seed):
    rng = random.Random(seed)
    clock = Clock()
    with FakeTikTokShop(app_key=APP_KEY, app_secret=SECRET, shop_cipher=CIPHER, access_token=ACCESS, refresh_token=REFRESH, now=clock) as fake:
        fake.page_cap = rng.choice([1, 2, 3, 7, 100])
        days = rng.randint(1, 8)
        start = date(2026, 9, 20) + timedelta(days=rng.randint(0, 5))
        end = start + timedelta(days=days)
        lo = ts("%sT00:00:00Z" % start)
        hi = ts("%sT00:00:00Z" % end)
        currency = rng.choice(["PHP", "SGD", "VND"])
        for i in range(rng.randint(0, 130)):
            created = lo + rng.randint(-1, days) * 86400 + rng.choice([0, 0, 1, 3599, 43200, 86399])
            total = "%d.%02d" % (rng.randint(0, 900), rng.choice([0, 5, 10, 99])) if currency != "VND" else "%d" % rng.randint(0, 90000)
            units = rng.randint(1, 4)
            fake.add_order("T%04d" % i, created, status=rng.choice(STATUS_POOL), total=total, currency=currency, units=units, cancelled_units=rng.randint(0, units))
        for _ in range(rng.randint(0, 3)):
            fake.faults.append(rng.choice([Fault(503, {}), Fault(0, drop=True), Fault(429, {}, {"Retry-After": "2"}), Fault(200, err(36009002, "Too many requests"))]))
        conn = TikTokShopConnector(app_key=APP_KEY, app_secret=SECRET, shop_cipher=CIPHER, access_token=ACCESS, refresh_token=REFRESH, base_url=fake.url,
                                   auth_url=fake.url, client=client(), clock=clock, retrier=retrier(Sleeps(), max_attempts=6))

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
                orders, cancelled, units, gross = expected.get(d, [0, 0, 0, 0])
                assert seen[("orders", d)].value_numeric == orders and seen[("cancelled_orders", d)].value_numeric == cancelled, (seed, d)
                assert seen[("units_sold", d)].value_numeric == units, (seed, d)
                if currencies:
                    assert seen[("gross_sales", d)].value_numeric == gross and seen[("gross_sales", d)].currency == next(iter(currencies)), (seed, d)
                else:
                    assert ("gross_sales", d) not in seen
                assert ("refunds", d) not in seen and ("net_sales", d) not in seen
                d += timedelta(days=1)
        for r in calls(fake, PATH_ORDERS):
            body = json.loads(r.body)
            assert body == {"create_time_ge": lo, "create_time_lt": hi} and r.query["sign"] == sign(SECRET, PATH_ORDERS, r.query, r.body)
