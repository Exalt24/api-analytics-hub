"""The GoAffPro commission check, on the two real dev store test sales in examples/affiliate/ and on hand-changed copies of them."""
from __future__ import annotations

import copy
import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from app.affiliate import reconcile as r

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "affiliate"
SALES = EXAMPLES / "goaffpro_sales_dev_store.csv"
ORDERS = EXAMPLES / "shopify_orders_dev_store.json"
WHO = "sample.creator@example.com"
COUPONS = {"CREATOR10": WHO}


def world():
    return r.read_sales(SALES), json.loads(ORDERS.read_text(encoding="utf-8"))


def run(sales, orders, rate="15", coupons=COUPONS):
    return r.check(sales, orders, rate=Decimal(rate), coupons=coupons)


def kinds(items, action="hold"):
    return sorted((i.kind, i.order) for i in items if i.action == action)


def sale(sales, number):
    return next(row for row in sales if row["Order Number"] == number)


def order(orders, name):
    return next(o for o in orders if o["name"] == name)


def test_the_real_export_reconciles_with_the_real_orders():
    items, payable = run(*world())
    assert kinds(items) == []
    assert kinds(items, "review") == [("coupon only", "#1102"), ("test order", "#1101"), ("test order", "#1102")]
    assert payable == {WHO: Decimal("198.89")}


@pytest.mark.parametrize("amount, held", [("117.89", False), ("117.90", False), ("117.88", False), ("117.91", True), ("117.87", True), ("78.60", True)])
def test_commission_is_allowed_one_cent_of_rounding(amount, held):
    sales, orders = world()
    sale(sales, "#1101")["Affiliate Commission"] = amount
    items, _ = run(sales, orders)
    assert (("wrong commission", "#1101") in kinds(items)) is held


def test_a_different_rate_holds_every_sale():
    items, payable = run(*world(), rate="10")
    assert kinds(items) == [("wrong commission", "#1101"), ("wrong commission", "#1102")]
    assert payable == {}


@pytest.mark.parametrize("field, value, kind", [
    ("cancelledAt", "2026-12-24T06:00:00Z", "cancelled"),
    ("displayFinancialStatus", "PENDING", "not paid"),
    ("totalRefundedSet", {"shopMoney": {"amount": "10.0"}}, "refunded"),
    ("email", "Sample.Creator@example.com", "self referral"),
    ("discountCodes", [], "wrong code"),
])
def test_each_order_problem_holds_that_sale_only(field, value, kind):
    sales, orders = world()
    order(orders, "#1102")[field] = value
    items, payable = run(sales, orders)
    assert kinds(items) == [(kind, "#1102")]
    assert payable == {WHO: Decimal("117.89")}


def test_a_missing_order_is_held():
    sales, orders = world()
    items, payable = run(sales, [o for o in orders if o["name"] != "#1102"])
    assert kinds(items) == [("missing order", "#1102")]
    assert payable == {WHO: Decimal("117.89")}


def test_a_sale_listed_twice_is_not_paid_at_all():
    sales, orders = world()
    sales.append(dict(sale(sales, "#1101")))
    items, payable = run(sales, orders)
    assert kinds(items) == [("duplicate", "#1101"), ("duplicate", "#1101")]
    assert payable == {WHO: Decimal("81.00")}


def test_a_coupon_order_with_no_sale_is_listed():
    sales, orders = world()
    extra = copy.deepcopy(order(orders, "#1102"))
    extra.update(legacyResourceId="1", name="#1103", discountCodes=["creator10"])
    cancelled = dict(copy.deepcopy(extra), legacyResourceId="2", name="#1104", cancelledAt="2026-12-24T06:00:00Z")
    items, _ = run(sales, orders + [extra, cancelled])
    assert ("not attributed", "#1103") in kinds(items, "review")
    assert ("not attributed", "#1104") not in kinds(items, "review")


@pytest.mark.parametrize("rate", ["0", "-1", "101"])
def test_an_impossible_rate_is_refused(rate):
    with pytest.raises(r.Unreadable):
        run(*world(), rate=rate)


@pytest.mark.parametrize("bad", ["abc", "", "NaN", "-5"])
def test_an_unreadable_commission_stops(bad):
    sales, orders = world()
    sale(sales, "#1101")["Affiliate Commission"] = bad
    with pytest.raises(r.Unreadable):
        run(sales, orders)


def test_a_missing_column_or_order_id_writes_nothing(tmp_path, capsys):
    broken = tmp_path / "sales.csv"
    out = tmp_path / "review.csv"
    for text in ("Order Number\n#1\n", SALES.read_text(encoding="utf-8").replace("19129634488541", "")):
        broken.write_text(text, encoding="utf-8")
        assert r.main(["check", "--sales", str(broken), "--orders", str(ORDERS), "--rate", "15", "--out", str(out)]) == 2
        assert not out.exists()
    assert "Stopped" in capsys.readouterr().err


def test_the_command_writes_the_list_and_never_over_an_input(tmp_path):
    # Copies, because the mutation check removes the input guard and the command then writes over its input.
    sales, orders = tmp_path / "sales.csv", tmp_path / "orders.json"
    sales.write_bytes(SALES.read_bytes())
    orders.write_bytes(ORDERS.read_bytes())
    out = tmp_path / "review.csv"
    args = ["check", "--sales", str(sales), "--orders", str(orders), "--rate", "15", "--coupon", "CREATOR10=" + WHO, "--out"]
    assert r.main(args + [str(out)]) == 0
    assert out.read_text(encoding="utf-8").splitlines()[0] == ",".join(r.REVIEW_HEADER)
    for source in (sales, orders):
        before = source.read_bytes()
        assert r.main(args + [str(source)]) == 2
        assert source.read_bytes() == before


def test_a_formula_in_an_affiliate_field_is_not_left_live(tmp_path):
    path = tmp_path / "review.csv"
    r.write_review([r.Item("hold", "duplicate", "#1", "=cmd()")], path)
    assert "'=cmd()" in path.read_text(encoding="utf-8")


def _client(pages):
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json=pages[len(seen) - 1])

    return httpx.Client(transport=httpx.MockTransport(handler)), seen


def test_fetch_follows_every_page():
    def page(n, more):
        return {"data": {"orders": {"pageInfo": {"hasNextPage": more, "endCursor": "c%d" % n}, "nodes": [{"name": "#%d" % n}]}}}

    client, seen = _client([page(1, True), page(2, False)])
    assert [o["name"] for o in r.fetch_orders("x.myshopify.com", "t", "2026-12-01", client)] == ["#1", "#2"]
    assert seen[1]["variables"]["after"] == "c1"


def test_fetch_stops_on_a_graphql_error():
    client, _ = _client([{"errors": [{"message": "Access denied"}]}])
    with pytest.raises(r.Unreadable):
        r.fetch_orders("x.myshopify.com", "t", "2026-12-01", client)


def test_fetch_waits_out_a_throttled_shopify_and_keeps_what_it_already_read(monkeypatch):
    slept = []
    monkeypatch.setattr(r.time, "sleep", slept.append)
    throttled = {"errors": [{"message": "Throttled", "extensions": {"code": "THROTTLED"}}],
                 "extensions": {"cost": {"requestedQueryCost": 502, "throttleStatus": {"currentlyAvailable": 2, "restoreRate": 100.0}}}}
    def page(n, more):
        return {"data": {"orders": {"pageInfo": {"hasNextPage": more, "endCursor": "c%d" % n}, "nodes": [{"name": "#%d" % n}]}}}

    client, seen = _client([page(1, True), throttled, page(2, False)])
    assert len(r.fetch_orders("s.myshopify.com", "t", "2026-01-01", client)) == 2
    assert slept == [5.0] and len(seen) == 3


def test_fetch_gives_up_on_a_shopify_that_never_stops_throttling(monkeypatch):
    monkeypatch.setattr(r.time, "sleep", lambda seconds: None)
    client, seen = _client([{"errors": [{"message": "Throttled", "extensions": {"code": "THROTTLED"}}]}] * 40)
    with pytest.raises(r.Unreadable, match="Throttled"):
        r.fetch_orders("s.myshopify.com", "t", "2026-01-01", client)
    assert 5 <= len(seen) <= 20
