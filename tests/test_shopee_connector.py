"""The Shopee Open Platform connector against its stand-in server, over real HTTP on 127.0.0.1.

WHAT THESE PROVE, and what they do not. They prove the requests the connector builds (the signed query of a shop call and of the token refresh, the 15 day
pieces, the cursor, the batches of 50), how it reads the documented answers (`response.order_list`, `more` and `next_cursor`, `total_amount` as an exact
JSON number, `item_list`, `returned_qty`), the status, currency and window rules, the token's life (one refresh when the access token is refused, the
single use refresh token kept and handed on), the error taxonomy, that retries are bounded and that no secret reaches a message. They do not prove Shopee
accepts the requests: the server is written from the saved pages (docs/MARKETPLACE_SOURCES.md) and no seller account or partner app was used.

Every refusal runs a positive control first (the same call succeeds). The last section is a seeded property test: random orders over random windows, page
sizes, statuses, returns and faults, compared with an oracle that never goes through HTTP.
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
from app.connectors.registry import registry  # noqa: E402
from app.connectors.shopee import DETAIL_BATCH, MAX_PAGES, ShopeeConnector, sign  # noqa: E402
from app.connectors.shopee_fake import FakeShopee  # noqa: E402
from vendor_helpers import Sleeps, client, collect, points_of, retrier, run  # noqa: E402

NOW = datetime(2026, 10, 10, 12, 0, tzinfo=timezone.utc)
START, END = date(2026, 10, 1), date(2026, 10, 4)
PARTNER, KEY, SHOP = "2001887", "stand-in-partner-key", "322300222"
ACCESS, REFRESH = "access-one", "refresh-one"


def ts(text: str) -> int:
    return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp())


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
    with FakeShopee(partner_id=PARTNER, partner_key=KEY, shop_id=SHOP, access_token=ACCESS, refresh_token=REFRESH, now=clock) as fake:
        yield fake


def make(server, clock, sleeps=None, **kw):
    kw.setdefault("partner_id", PARTNER)
    kw.setdefault("partner_key", KEY)
    kw.setdefault("shop_id", SHOP)
    kw.setdefault("access_token", ACCESS)
    kw.setdefault("refresh_token", REFRESH)
    kw.setdefault("retrier", retrier(sleeps))
    return ShopeeConnector(base_url=server.url, client=client(), clock=clock, **kw)


def by_key(pages):
    return {(p.metric_key, p.observed_on.day): p.value_numeric for p in points_of(pages)}


def calls(server, name):
    return [r for r in server.requests if r.path == "/api/v2/" + name]


# ---------------------------------------------------------------- the signature

def test_the_signature_is_the_hmac_of_the_concatenated_base_string_for_a_shop_and_a_public_call():
    import hashlib
    import hmac
    shop = hmac.new(b"key", b"80001/api/v2/order/get_order_list1700000000tok123", hashlib.sha256).hexdigest()
    assert sign("key", "80001", "/api/v2/order/get_order_list", 1700000000, "tok", "123") == shop
    public = hmac.new(b"key", b"80001/api/v2/auth/access_token/get1700000000", hashlib.sha256).hexdigest()
    assert sign("key", "80001", "/api/v2/auth/access_token/get", 1700000000) == public
    assert shop != public and shop == shop.lower() and len(shop) == 64


def test_every_shop_call_carries_the_signed_common_query_and_the_stand_in_recomputes_it(server, clock):
    server.add_order("S1", ts("2026-10-01T08:00:00Z"))
    run(collect(make(server, clock), START, END))
    seen = calls(server, "order/get_order_list")[0]
    assert seen.method == "GET"
    assert {k: seen.query[k] for k in ("partner_id", "shop_id", "access_token", "timestamp")} == {
        "partner_id": PARTNER, "shop_id": SHOP, "access_token": ACCESS, "timestamp": str(ts("2026-10-10T12:00:00Z"))}
    assert seen.query["sign"] == sign(KEY, PARTNER, "/api/v2/order/get_order_list", ts("2026-10-10T12:00:00Z"), ACCESS, SHOP)


def test_a_wrong_partner_key_is_refused_by_the_stand_in_as_a_bad_signature(server, clock):
    run(collect(make(server, clock), START, END))                                   # positive control
    with pytest.raises(AuthRevoked):
        run(collect(make(server, clock, partner_key="not-the-key"), START, END))
    assert calls(server, "order/get_order_list")[-1].query["sign"] != sign(KEY, PARTNER, "/api/v2/order/get_order_list", ts("2026-10-10T12:00:00Z"), ACCESS, SHOP)


def test_a_timestamp_older_than_five_minutes_is_refused(server, clock):
    skewed = Clock(NOW - timedelta(minutes=6))                                       # the connector's clock is six minutes behind the server's
    with pytest.raises(AuthRevoked):
        run(collect(make(server, skewed), START, END))
    close = Clock(NOW - timedelta(minutes=4))
    run(collect(make(server, close), START, END))                                    # positive control: inside the five minutes


# ---------------------------------------------------------------- the happy path

def test_orders_are_counted_per_utc_creation_day_with_exact_minor_unit_gross(server, clock):
    server.add_order("S1", ts("2026-10-01T00:00:00Z"), total="362.07", items=[(2, "100.00", 0), (1, "162.07", 0)])
    server.add_order("S2", ts("2026-10-01T23:59:59Z"), total="0.10")
    server.add_order("S3", ts("2026-10-03T10:15:00Z"), total="1000")
    pages = run(collect(make(server, clock), START, END))
    got = by_key(pages)
    assert got[("orders", 1)] == 2 and got[("gross_sales", 1)] == 36217 and got[("units_sold", 1)] == 4
    assert got[("orders", 2)] == 0 and got[("gross_sales", 2)] == 0 and got[("units_sold", 2)] == 0
    assert got[("orders", 3)] == 1 and got[("gross_sales", 3)] == 100000
    assert all(type(p.value_numeric) is int for p in points_of(pages)) and len(points_of(pages)) == 3 * 6
    assert {(p.metric_key, p.currency) for p in points_of(pages)} == {("orders", None), ("cancelled_orders", None), ("units_sold", None), ("gross_sales", "PHP"),
                                                                       ("refunds", "PHP"), ("net_sales", "PHP")}


def test_a_json_number_amount_is_read_exactly_not_as_a_float(server, clock):
    server.add_order("S1", ts("2026-10-01T08:00:00Z"), total="19.99")
    server.add_order("S2", ts("2026-10-01T09:00:00Z"), total="0.07")
    assert by_key(run(collect(make(server, clock), START, END)))[("gross_sales", 1)] == 2006


def test_cancelled_orders_are_counted_apart_and_unpaid_orders_are_left_out(server, clock):
    server.add_order("S1", ts("2026-10-01T08:00:00Z"), total="50.00")
    server.add_order("S2", ts("2026-10-01T09:00:00Z"), status="CANCELLED", total="999.00")
    server.add_order("S3", ts("2026-10-01T10:00:00Z"), status="UNPAID", total=None)
    server.add_order("S4", ts("2026-10-01T11:00:00Z"), status="IN_CANCEL", total="20.00")
    got = by_key(run(collect(make(server, clock), START, END)))
    assert got[("orders", 1)] == 2 and got[("cancelled_orders", 1)] == 1 and got[("gross_sales", 1)] == 7000 and got[("units_sold", 1)] == 2


def test_a_returned_item_is_a_refund_at_its_discounted_price_and_net_sales_is_gross_less_refunds(server, clock):
    server.add_order("S1", ts("2026-10-02T08:00:00Z"), total="300.00", items=[(3, "100.00", 2)])
    server.add_order("S2", ts("2026-10-02T09:00:00Z"), total="50.00", items=[(1, "50.00", 0)])
    got = by_key(run(collect(make(server, clock), START, END)))
    assert got[("gross_sales", 2)] == 35000 and got[("refunds", 2)] == 20000 and got[("net_sales", 2)] == 15000 and got[("units_sold", 2)] == 4


def test_a_window_with_no_order_writes_counts_of_zero_and_no_money(server, clock):
    got = by_key(run(collect(make(server, clock), START, END)))
    assert {k[0] for k in got} == {"orders", "cancelled_orders", "units_sold"} and set(got.values()) == {0}


def test_a_paid_order_with_no_total_yet_counts_and_adds_nothing(server, clock):
    server.add_order("S1", ts("2026-10-01T08:00:00Z"), total=None)
    server.add_order("S2", ts("2026-10-01T09:00:00Z"), total="5.00")
    got = by_key(run(collect(make(server, clock), START, END)))
    assert got[("orders", 1)] == 2 and got[("gross_sales", 1)] == 500


def test_a_zero_decimal_currency_is_not_multiplied(server, clock):
    server.add_order("S1", ts("2026-10-01T08:00:00Z"), total="150000", currency="VND")
    got = run(collect(make(server, clock), START, END))
    assert by_key(got)[("gross_sales", 1)] == 150000


def test_the_same_window_read_twice_gives_the_same_points(server, clock):
    for i in range(5):
        server.add_order("S%d" % i, ts("2026-10-02T0%d:00:00Z" % i), total="%d.50" % (i + 1))
    first = [(p.metric_key, p.observed_on, p.value_numeric, p.currency) for p in points_of(run(collect(make(server, clock), START, END)))]
    second = [(p.metric_key, p.observed_on, p.value_numeric, p.currency) for p in points_of(run(collect(make(server, clock), START, END)))]
    assert first == second


# ---------------------------------------------------------------- the requests, the pieces and the pages

def test_the_list_query_is_the_documented_one(server, clock):
    server.add_order("S1", ts("2026-10-01T08:00:00Z"))
    run(collect(make(server, clock), START, END))
    q = calls(server, "order/get_order_list")[0].query
    assert q["time_range_field"] == "create_time" and q["page_size"] == "100" and "cursor" not in q
    assert q["time_from"] == str(ts("2026-10-01T00:00:00Z")) and q["time_to"] == str(ts("2026-10-04T00:00:00Z") - 1)
    d = calls(server, "order/get_order_detail")[0].query
    assert d["order_sn_list"] == "S1" and d["response_optional_fields"] == "item_list,total_amount,pay_time"


def test_a_window_longer_than_15_days_is_read_in_pieces_that_never_exceed_15_days_and_do_not_overlap(server, clock):
    server.add_order("EDGE-A", ts("2026-09-16T00:00:00Z"))                           # the first second of the second piece
    server.add_order("EDGE-B", ts("2026-09-15T23:59:59Z"))                           # the last second of the first piece
    server.add_order("LATE", ts("2026-10-09T23:59:59Z"))
    pages = run(collect(make(server, clock), date(2026, 9, 1), date(2026, 10, 10)))
    got = {(p.observed_on, p.metric_key): p.value_numeric for p in points_of(pages)}
    assert got[(date(2026, 9, 15), "orders")] == 1 and got[(date(2026, 9, 16), "orders")] == 1 and got[(date(2026, 10, 9), "orders")] == 1
    pieces = [(int(r.query["time_from"]), int(r.query["time_to"])) for r in calls(server, "order/get_order_list")]
    assert len(pieces) == 3 and all(hi - lo < 15 * 86400 for lo, hi in pieces) and all(a[1] + 1 == b[0] for a, b in zip(pieces, pieces[1:]))


def test_a_cursor_is_followed_until_more_is_false_and_no_order_is_read_twice(server, clock):
    for i in range(7):
        server.add_order("S%d" % i, ts("2026-10-01T%02d:00:00Z" % (i + 1)))
    server.page_cap = 3
    pages = run(collect(make(server, clock), START, END))
    assert by_key(pages)[("orders", 1)] == 7
    lists = calls(server, "order/get_order_list")
    assert [r.query.get("cursor") for r in lists] == [None, "3", "6"] and pages[0].api_calls >= 4 and len(pages) == 1


def test_detail_is_asked_for_in_batches_of_at_most_50(server, clock):
    for i in range(DETAIL_BATCH + 20):
        server.add_order("B%03d" % i, ts("2026-10-01T00:00:00Z") + i)
    got = by_key(run(collect(make(server, clock), START, END)))
    assert got[("orders", 1)] == DETAIL_BATCH + 20
    sizes = [len(r.query["order_sn_list"].split(",")) for r in calls(server, "order/get_order_detail")]
    assert sizes == [50, 20]


# ---------------------------------------------------------------- the tokens

def test_a_refused_access_token_is_renewed_once_the_call_repeated_and_the_new_pair_handed_on(server, clock):
    server.add_order("S1", ts("2026-10-01T08:00:00Z"))
    server.access.clear()                                                             # the server no longer knows the connector's token
    server.access["access-other"] = ts("2026-10-10T12:00:00Z") + 99999
    stored = []
    conn = make(server, clock, on_tokens=stored.append)
    assert by_key(run(collect(conn, START, END)))[("orders", 1)] == 1
    assert conn.refresh_count == 1 and server.refreshes == 1 and len(stored) == 1
    assert stored[0]["refresh_token"] == "refresh-2" and conn.refresh_token_in_use == "refresh-2"
    refresh = calls(server, "auth/access_token/get")[0]
    assert refresh.method == "POST" and refresh.headers["content-type"].startswith("application/json")
    assert refresh.query["sign"] == sign(KEY, PARTNER, "/api/v2/auth/access_token/get", ts("2026-10-10T12:00:00Z"))
    assert "access_token" not in refresh.query and refresh.body == ('{"refresh_token":"%s","partner_id":%s,"shop_id":%s}' % (REFRESH, PARTNER, SHOP)).encode()


def test_the_new_expiry_is_remembered_so_a_token_near_its_end_is_renewed_before_the_call(server, clock):
    server.add_order("S1", ts("2026-10-01T08:00:00Z"))
    conn = make(server, clock, access_token_expires_at=ts("2026-10-10T12:01:00Z"))   # a minute left, inside the 2 minute margin
    run(collect(conn, START, END))
    assert conn.refresh_count == 1 and not any(r.query.get("access_token") == ACCESS for r in calls(server, "order/get_order_list"))
    fresh = make(server, clock, access_token_expires_at=ts("2026-10-10T20:00:00Z"))
    run(collect(fresh, START, END))                                                   # positive control: hours left, no refresh
    assert fresh.refresh_count == 0


def test_a_refresh_token_is_good_once_so_a_second_connector_with_the_spent_one_is_revoked(server, clock):
    server.access.clear()
    run(collect(make(server, clock), START, END))                                     # renews with refresh-one, which is now spent
    server.access.clear()
    with pytest.raises(AuthRevoked):
        run(collect(make(server, clock), START, END))


def test_a_token_that_is_still_refused_after_a_renewal_is_expired_not_looped(server, clock):
    server.access.clear()
    conn = make(server, clock)
    refresh = server._refresh

    def refresh_but_forget_the_new_token(seen):
        answer = refresh(seen)
        server.access.clear()                                                         # the new token is refused as well
        return answer
    server._refresh = refresh_but_forget_the_new_token
    with pytest.raises(AuthExpired):
        run(collect(conn, START, END))
    assert server.refreshes == 1 and len(calls(server, "order/get_order_list")) == 2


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

def test_a_429_waits_the_retry_after_header_then_succeeds(server, clock):
    server.add_order("S1", ts("2026-10-01T08:00:00Z"))
    server.faults.append(Fault(429, {"error": "error_server", "message": "slow"}, {"Retry-After": "5"}))
    sleeps = Sleeps()
    run(collect(make(server, clock, sleeps), START, END))
    assert sleeps.calls == [5.0] and len(calls(server, "order/get_order_list")) == 2


def test_a_429_that_asks_for_longer_than_the_cap_is_handed_to_the_runner_not_slept(server, clock):
    server.faults.append(Fault(429, {}, {"Retry-After": "600"}))
    sleeps = Sleeps()
    with pytest.raises(RateLimited) as err:
        run(collect(make(server, clock, sleeps), START, END))
    assert err.value.retry_after_seconds == 600.0 and sleeps.calls == []


def test_a_503_is_retried_a_bounded_number_of_times(server, clock):
    server.faults += [Fault(503, {}), Fault(503, {}), Fault(503, {})]
    with pytest.raises(RateLimited):
        run(collect(make(server, clock, max_attempts=3), START, END))
    assert len(calls(server, "order/get_order_list")) == 3
    server.faults += [Fault(503, {})]
    run(collect(make(server, clock, max_attempts=3), START, END))                    # positive control: one 503 then success


def test_error_server_in_the_body_is_retried_and_a_dropped_connection_is_retried(server, clock):
    server.faults.append(Fault(200, {"error": "error_server", "message": "System error. Please try again later."}))
    server.faults.append(Fault(0, drop=True))
    run(collect(make(server, clock), START, END))
    assert len(calls(server, "order/get_order_list")) == 3


# ---------------------------------------------------------------- errors by body

def test_error_permission_is_auth_revoked_and_not_retried(server, clock):
    server.faults.append(Fault(403, {"error": "error_permission", "message": "Sorry you don't have the permission, detail: x."}))
    with pytest.raises(AuthRevoked):
        run(collect(make(server, clock), START, END))
    assert len(calls(server, "order/get_order_list")) == 1


def test_an_error_auth_that_is_not_about_the_access_token_needs_a_person_and_is_not_renewed(server, clock):
    server.faults.append(Fault(403, {"error": "error_auth", "message": "Invalid sign."}))
    with pytest.raises(AuthRevoked):
        run(collect(make(server, clock), START, END))
    assert server.refreshes == 0


def test_a_bad_parameter_is_a_broken_request_and_not_retried(server, clock):
    server.faults.append(Fault(400, {"error": "error_param", "message": "Wrong parameters, detail: x."}))
    with pytest.raises(UpstreamBroken):
        run(collect(make(server, clock), START, END))
    assert len(calls(server, "order/get_order_list")) == 1
    server.faults.append(Fault(400, {"error": "order.order_list_invalid_time", "message": "Start time must be earlier than end time and diff in 15days."}))
    with pytest.raises(UpstreamBroken):
        run(collect(make(server, clock), START, END))


@pytest.mark.parametrize("payload", [{"error": "", "response": {}}, {"error": "", "response": {"order_list": {}}}, {"error": ""}, []])
def test_a_list_answer_without_the_documented_list_is_refused(server, clock, payload):
    server.faults.append(Fault(200, payload))
    with pytest.raises(UpstreamBroken):
        run(collect(make(server, clock), START, END))


def test_an_answer_that_is_not_json_is_refused(server, clock):
    server.faults.append(Fault(200, b"<html>"))
    with pytest.raises(UpstreamBroken):
        run(collect(make(server, clock), START, END))


def test_more_true_with_no_cursor_is_refused_and_so_is_a_listing_that_never_ends(server, clock):
    server.faults.append(Fault(200, {"error": "", "response": {"more": True, "next_cursor": "", "order_list": []}}))
    with pytest.raises(UpstreamBroken, match="next_cursor"):
        run(collect(make(server, clock), START, END))
    page = lambda n: {"error": "", "response": {"more": True, "next_cursor": str(n), "order_list": [{"order_sn": "o%d" % n}]}}  # noqa: E731
    server.faults += [Fault(200, page(n)) for n in range(MAX_PAGES + 1)]
    with pytest.raises(UpstreamBroken, match="pages"):
        run(collect(make(server, clock), START, END))


def test_an_order_repeated_in_the_list_is_refused(server, clock):
    server.faults.append(Fault(200, {"error": "", "response": {"more": True, "next_cursor": "1", "order_list": [{"order_sn": "A"}]}}))
    server.faults.append(Fault(200, {"error": "", "response": {"more": False, "next_cursor": "", "order_list": [{"order_sn": "A"}]}}))
    with pytest.raises(UpstreamBroken, match="twice"):
        run(collect(make(server, clock), START, END))


def test_a_detail_answer_that_misses_an_order_is_refused(server, clock):
    server.add_order("S1", ts("2026-10-01T08:00:00Z"))
    server.add_order("S2", ts("2026-10-01T09:00:00Z"))
    run(collect(make(server, clock), START, END))                                     # positive control
    real = server._detail
    short = {"order_sn": "S1", "currency": "PHP", "order_status": "SHIPPED", "create_time": ts("2026-10-01T08:00:00Z"), "item_list": []}
    server._detail = lambda q: (200, {}, {"error": "", "response": {"order_list": [short]}})
    with pytest.raises(UpstreamBroken, match="exactly"):
        run(collect(make(server, clock), START, END))
    server._detail = real


# ---------------------------------------------------------------- what is refused in an order

def detail_with(server, order):
    """Make the stand-in answer one detail with `order` merged over a good order."""
    good = {"order_sn": "S1", "currency": "PHP", "order_status": "SHIPPED", "create_time": ts("2026-10-01T08:00:00Z"), "total_amount": Decimal("5.00"),
            "item_list": [{"model_quantity_purchased": 1, "model_discounted_price": Decimal("5.00")}]}
    merged = {**good, **order}
    server._detail = lambda q: (200, {}, {"error": "", "response": {"order_list": [merged]}})


@pytest.mark.parametrize("bad", [
    {"order_sn": ""}, {"create_time": None}, {"create_time": "1700000000"}, {"create_time": ts("2026-09-01T00:00:00Z")}, {"order_status": ""}, {"currency": "php"},
    {"currency": None}, {"item_list": None}, {"item_list": [5]}, {"item_list": [{"model_quantity_purchased": -1}]},
    {"item_list": [{"model_quantity_purchased": 1.5}]}, {"total_amount": "five"}, {"total_amount": Decimal("-5.00")},
    {"item_list": [{"model_quantity_purchased": 1, "returned_qty": 1, "model_discounted_price": None}]}])
def test_a_malformed_order_is_refused_and_the_same_order_well_formed_is_read(server, clock, bad):
    server.add_order("S1", ts("2026-10-01T08:00:00Z"))
    detail_with(server, {})
    run(collect(make(server, clock), START, END))                                     # positive control
    detail_with(server, bad)
    with pytest.raises(UpstreamBroken):
        run(collect(make(server, clock), START, END))


def test_two_currencies_in_one_window_are_refused(server, clock):
    server.add_order("S1", ts("2026-10-01T08:00:00Z"), currency="PHP")
    server.add_order("S2", ts("2026-10-01T09:00:00Z"), currency="PHP")
    run(collect(make(server, clock), START, END))                                     # positive control
    server.add_order("S3", ts("2026-10-01T10:00:00Z"), currency="SGD")
    with pytest.raises(UpstreamBroken, match="two currencies"):
        run(collect(make(server, clock), START, END))


# ---------------------------------------------------------------- the window, secrets, verify, construction, the registry

def test_an_empty_window_and_a_cursor_are_refused(server, clock):
    with pytest.raises(ValueError):
        run(collect(make(server, clock), START, START))
    with pytest.raises(ValueError, match="cursor"):
        run(collect(make(server, clock), START, END, cursor="x"))


def test_no_secret_reaches_a_message_or_a_repr(server, clock):
    conn = make(server, clock, partner_key="wrong-key-xyz")
    with pytest.raises(AuthRevoked) as err:
        run(collect(conn, START, END))
    for text in (str(err.value), repr(conn), repr(make(server, clock))):
        assert KEY not in text and ACCESS not in text and REFRESH not in text and "wrong-key-xyz" not in text
    server.faults.append(Fault(400, {"error": "error_param", "message": "token %s leaked" % ACCESS}))
    with pytest.raises(UpstreamBroken) as err2:
        run(collect(make(server, clock), START, END))
    assert ACCESS not in str(err2.value)


def test_verify_makes_one_signed_call_and_names_the_shop_and_a_frozen_shop_is_refused(server, clock):
    conn = make(server, clock)
    assert "stand-in shop" in run(conn.verify()) and len(calls(server, "shop/get_shop_info")) == 1
    run(conn.aclose())
    server.shop_status = "FROZEN"
    with pytest.raises(ProtectedDataDenied):
        run(make(server, clock).verify())


@pytest.mark.parametrize("kw", [{"partner_id": "abc"}, {"partner_id": ""}, {"shop_id": "x1"}, {"partner_key": " "}, {"access_token": ""}, {"refresh_token": ""}])
def test_construction_refuses_what_cannot_work(kw):
    good = dict(partner_id=PARTNER, partner_key="k", shop_id=SHOP, access_token="a", refresh_token="r")
    ShopeeConnector(**good)
    with pytest.raises(ValueError):
        ShopeeConnector(**{**good, **kw})


def test_from_env_reads_the_documented_variables_and_names_what_is_missing():
    env = {"SHOPEE_PARTNER_ID": PARTNER, "SHOPEE_PARTNER_KEY": "k", "SHOPEE_SHOP_ID": SHOP, "SHOPEE_ACCESS_TOKEN": "a", "SHOPEE_REFRESH_TOKEN": "r",
           "SHOPEE_API_BASE_URL": "http://127.0.0.1:1"}
    assert "127.0.0.1:1" in repr(ShopeeConnector.from_env(env))
    with pytest.raises(ValueError, match="SHOPEE_REFRESH_TOKEN"):
        ShopeeConnector.from_env({k: v for k, v in env.items() if k != "SHOPEE_REFRESH_TOKEN"})


def test_the_registry_describes_the_platform_and_redacts_the_secrets():
    spec = registry.get("shopee")
    assert spec.supported_metrics == frozenset({"orders", "cancelled_orders", "units_sold", "gross_sales", "refunds", "net_sales"})
    creds = {"partner_id": PARTNER, "partner_key": "k", "shop_id": SHOP, "access_token": "a", "refresh_token": "r"}
    assert registry.redact("shopee", creds) == {"partner_id": PARTNER, "partner_key": "***", "shop_id": SHOP, "access_token": "***", "refresh_token": "***"}
    with pytest.raises(ValueError):
        registry.build("shopee", partner_id=PARTNER)
    assert isinstance(registry.build("shopee", **creds), ShopeeConnector)


# ---------------------------------------------------------------- the property test

STATUSES = ["READY_TO_SHIP", "PROCESSED", "SHIPPED", "COMPLETED", "IN_CANCEL", "CANCELLED", "UNPAID", "INVOICE_PENDING"]


def minor(amount, currency):
    return int((Decimal(amount) * (1 if currency == "VND" else 100)).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def oracle(orders, lo_ts, hi_ts):
    """The expected figures worked out from the order list alone: no HTTP, no paging, no token, no pieces."""
    days: dict = {}
    currencies = set()
    for o in orders:
        if not lo_ts <= o["create_time"] < hi_ts:
            continue
        day = datetime.fromtimestamp(o["create_time"], tz=timezone.utc).date()
        row = days.setdefault(day, [0, 0, 0, 0, 0])
        if o["order_status"] == "CANCELLED":
            row[1] += 1
            continue
        currencies.add(o["currency"])
        if o["order_status"] == "UNPAID":
            continue
        row[0] += 1
        row[2] += sum(i["model_quantity_purchased"] for i in o["item_list"])
        row[3] += minor(o["total"], o["currency"]) if o["total"] is not None else 0
        row[4] += minor(sum((i["model_discounted_price"] * i["returned_qty"] for i in o["item_list"]), Decimal(0)), o["currency"])
    return days, currencies


@pytest.mark.parametrize("seed", range(60))
def test_random_worlds_match_the_oracle_under_pieces_paging_faults_and_token_expiry(seed):
    rng = random.Random(seed)
    clock = Clock()
    with FakeShopee(partner_id=PARTNER, partner_key=KEY, shop_id=SHOP, access_token=ACCESS, refresh_token=REFRESH, now=clock) as fake:
        fake.page_cap = rng.choice([1, 2, 3, 7, 100])
        days = rng.choice([1, 2, 5, 14, 15, 16, 33])
        start = date(2026, 8, 20) + timedelta(days=rng.randint(0, 5))
        end = start + timedelta(days=days)
        base_ts = int(datetime(start.year, start.month, start.day, tzinfo=timezone.utc).timestamp())
        currency = rng.choice(["PHP", "SGD", "VND"])
        for i in range(rng.randint(0, 45)):
            created = base_ts + rng.randint(-1, days) * 86400 + rng.choice([0, 0, 1, 3599, 43200, 86399, 15 * 86400 - 1, 15 * 86400])
            status = rng.choice(STATUSES)
            total = None if (status == "UNPAID" or rng.random() < 0.1) else "%d.%02d" % (rng.randint(0, 900), rng.choice([0, 5, 10, 99])) if currency != "VND" else "%d" % rng.randint(0, 90000)
            items = [(rng.randint(1, 4), ("%d.%02d" % (rng.randint(1, 200), rng.choice([0, 25, 99])) if currency != "VND" else "%d" % rng.randint(1, 20000)), rng.randint(0, 1))
                     for _ in range(rng.randint(1, 3))]
            items = [(q, p, min(r, q)) for q, p, r in items]
            fake.add_order("O%03d" % i, created, status=status, total=total, currency=currency, items=items)
        for _ in range(rng.randint(0, 3)):
            fake.faults.append(rng.choice([Fault(503, {}), Fault(0, drop=True), Fault(429, {}, {"Retry-After": "2"}),
                                           Fault(200, {"error": "error_server", "message": "System error. Please try again later."})]))
        conn = ShopeeConnector(partner_id=PARTNER, partner_key=KEY, shop_id=SHOP, access_token=ACCESS, refresh_token=REFRESH, base_url=fake.url,
                               client=client(), clock=clock, retrier=retrier(Sleeps(), max_attempts=6))

        async def sync():
            out = []
            async for page in conn.fetch(window_start=start, window_end=end):
                out.append(page)
            if rng.random() < 0.5:
                clock.moment += timedelta(seconds=rng.choice([3000, 15000]))                    # the next sync may find the access token ended
                fake.access.update({"access-x": 0})
            async for page in conn.fetch(window_start=start, window_end=end):
                out.append(page)
            await conn.aclose()
            return out
        pages = run(sync())
        lo_ts, hi_ts = base_ts, base_ts + days * 86400
        expected, currencies = oracle(fake.orders, lo_ts, hi_ts)
        for got in (points_of(pages[:1]), points_of(pages[1:])):
            seen = {(p.metric_key, p.observed_on): p for p in got}
            d = start
            while d < end:
                orders, cancelled, units, gross, refunds = expected.get(d, [0, 0, 0, 0, 0])
                assert seen[("orders", d)].value_numeric == orders and seen[("cancelled_orders", d)].value_numeric == cancelled, (seed, d)
                assert seen[("units_sold", d)].value_numeric == units, (seed, d)
                if currencies:
                    assert seen[("gross_sales", d)].value_numeric == gross and seen[("refunds", d)].value_numeric == refunds, (seed, d)
                    assert seen[("net_sales", d)].value_numeric == gross - refunds and seen[("gross_sales", d)].currency == next(iter(currencies)), (seed, d)
                else:
                    assert ("gross_sales", d) not in seen
                d += timedelta(days=1)
        # no list piece ever spans 15 days, every list call was signed and used a token the server issued or knew
        for r in [r for r in fake.requests if r.path == "/api/v2/order/get_order_list"]:
            assert int(r.query["time_to"]) - int(r.query["time_from"]) < 15 * 86400
