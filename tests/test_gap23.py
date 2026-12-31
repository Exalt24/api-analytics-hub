"""What the reviews of 2026-12-31 (round 23) found in the sync: a refund older than the scheduled window never arrived, a returned item was taken off twice,
test orders counted as sales, and a single use token was lost when a run was cut short."""
from __future__ import annotations

import asyncio
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

httpx = pytest.importorskip("httpx")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import test_lazada_connector as lazada_t  # noqa: E402
import test_salesforce_connector as salesforce_t  # noqa: E402
import test_shopee_connector as shopee_t  # noqa: E402
import test_tiktok_shop_connector as tiktok_t  # noqa: E402
from app.connectors.registry import registry  # noqa: E402
from app.connectors.shopify import MANY_CHANGED_DAYS, ShopifyConnector  # noqa: E402
from app.sync import clock  # noqa: E402

AUG1, AUG3 = date(2026, 8, 1), date(2026, 8, 3)


def money(amount):
    return {"shopMoney": {"amount": amount, "currencyCode": "USD"}}


def order(day, placed, *, left=None, refunded=None, test=False, cancelled=False):
    """`placed` is the order as it was made, `left` what stands after returns and edits."""
    return {"id": "gid://shopify/Order/1", "createdAt": "%sT10:00:00Z" % day, "processedAt": "%sT10:00:00Z" % day, "test": test,
            "cancelledAt": "%sT11:00:00Z" % day if cancelled else None, "totalPriceSet": money(placed),
            "currentTotalPriceSet": money(placed if left is None else left), "totalRefundedSet": money(refunded or "0.00"), "customer": None}


def shop(orders, changed=()):
    """A shop that answers the orders query with `orders` and the changed-orders query with `changed`, and keeps what it was asked."""
    asked: list[tuple[str, str]] = []

    def handler(request):
        sent = json.loads(request.content)
        kind = "changed" if "ChangedOrders" in sent["query"] else "shop" if "shop {" in sent["query"] else "orders"
        asked.append((kind, sent["variables"].get("q", "")))
        nodes = list(changed) if kind == "changed" else list(orders)
        return httpx.Response(200, json={"data": {"shop": {"currencyCode": "USD"}, "orders": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": nodes}}})

    connector = ShopifyConnector(shop_domain="test.myshopify.com", access_token="shpat_x", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    return connector, asked


def figures(connector, start=AUG1, end=AUG3):
    async def go():
        return [p async for page in connector.fetch(window_start=start, window_end=end) for p in page.points]

    return {(p.metric_key, p.observed_on): p.value_numeric for p in asyncio.run(go())}


def test_a_returned_item_is_taken_off_once_and_test_and_unpaid_cancelled_orders_are_left_out():
    connector, _ = shop([
        order("2026-08-01", "100.00"),
        order("2026-08-01", "250.00", left="0.00", refunded="250.00"),          # returned with its item
        order("2026-08-01", "80.00", left="0.00", refunded="80.00", cancelled=True),
        order("2026-08-01", "999.00", test=True),
        order("2026-08-01", "40.00", left="0.00", cancelled=True),              # cancelled before any money moved
    ])
    got = figures(connector)
    assert [got[(k, AUG1)] for k in ("orders", "gross_sales", "refunds", "net_sales")] == [3, 43000, 33000, 10000]


@pytest.mark.parametrize("made, gross, net", [
    (order("2026-08-01", "100.00", refunded="20.00"), 10000, 8000),                       # money back, the item kept
    (order("2026-08-01", "100.00", left="70.00"), 7000, 7000),                            # an item taken off before it was paid for
    (order("2026-08-01", "100.00", left="130.00", refunded="10.00"), 13000, 12000),       # an item added, some money back
    (order("2026-08-01", "100.00", left="0.00", refunded="90.00"), 10000, 1000),          # returned, a fee kept
])
def test_each_kind_of_change_leaves_the_money_that_was_kept(made, gross, net):
    got = figures(shop([made])[0])
    assert (got[("gross_sales", AUG1)], got[("net_sales", AUG1)]) == (gross, net)


def test_an_order_changed_after_its_day_left_the_window_has_that_day_read_again():
    old = order("2026-07-10", "100.00", left="100.00", refunded="100.00")
    ancient = order("2026-01-05", "7.00")
    connector, asked = shop([old, ancient, order("2026-08-01", "5.00")], changed=[old, ancient])
    connector.changed_since = datetime(2026, 8, 2, 9, 30, tzinfo=timezone(timedelta(hours=8)))
    got = figures(connector)
    assert got[("refunds", date(2026, 7, 10))] == 10000 and got[("gross_sales", AUG1)] == 500
    assert ("orders", date(2026, 1, 5)) not in got, "a day far behind the stored history is left alone"
    assert asked[0] == ("changed", "updated_at:>='2026-08-02T01:20:00Z' processed_at:<=2026-08-01")
    assert [q for kind, q in asked if kind == "orders"][0] == "processed_at:>=2026-07-09 processed_at:<=2026-07-11"


def test_a_read_by_hand_asks_for_its_own_days_only():
    connector, asked = shop([order("2026-08-01", "5.00")], changed=[order("2026-07-10", "1.00")])
    figures(connector)
    assert [kind for kind, _ in asked] == ["orders"]


def test_many_changed_days_are_read_as_one_stretch():
    changed = [order("2026-07-%02d" % d, "1.00") for d in range(1, MANY_CHANGED_DAYS + 2)]
    connector, asked = shop(changed, changed=changed)
    connector.changed_since = datetime(2026, 8, 2, tzinfo=timezone.utc)
    got = figures(connector)
    assert [q for kind, q in asked if kind == "orders"] == ["processed_at:>=2026-06-30 processed_at:<=2026-08-03"]
    assert got[("orders", date(2026, 7, 5))] == 1


@pytest.mark.parametrize("platform", ["shopify", "shopee", "lazada", "odoo"])
def test_the_first_turn_of_a_day_reads_the_long_window(platform):
    today = date(2026, 12, 31)
    reach = registry.max_backfill_days(platform)
    assert clock.window_days(platform, today, today) == min(3, reach or 3)
    assert clock.window_days(platform, today - timedelta(days=1), today) == min(62, reach or 62)


class Killed(BaseException):
    """The process going away: nothing catches it, so whatever was not stored by now is gone."""


def renewed_then_killed(connector):
    """Run the connector until it has renewed its token, and end the run at the moment it says to keep it."""
    kept: list[dict] = []

    async def keep():
        kept.append(connector.rotated_credentials())
        raise Killed

    connector.keeper = keep

    async def go():
        async for _ in connector.fetch(window_start=shopee_t.START, window_end=shopee_t.END):
            pass

    with pytest.raises(Killed):
        asyncio.run(go())
    return kept


@pytest.mark.parametrize("module, fake", [(shopee_t, "FakeShopee"), (lazada_t, "FakeLazada"), (tiktok_t, "FakeTikTokShop")])
def test_a_marketplace_stores_its_new_token_the_moment_it_has_it(module, fake):
    clock_ = module.Clock()
    with _serving(module, clock_) as server:
        connector = module.make(server, clock_, access_token_expires_at=int(module.NOW.timestamp()) + 60)
        kept = renewed_then_killed(connector)
    assert kept[0]["refresh_token"] != module.REFRESH


def _serving(module, clock_):
    from contextlib import contextmanager

    return contextmanager(module.server.__wrapped__)(clock_)


def test_salesforce_stores_its_new_refresh_token_the_moment_it_has_it():
    with salesforce_t.FakeSalesforce(client_id=salesforce_t.CLIENT_ID, client_secret=salesforce_t.SECRET, refresh_token=salesforce_t.REFRESH, rotate=True) as server:
        kept = renewed_then_killed(salesforce_t.make(server))
    assert kept[0]["refresh_token"] != salesforce_t.REFRESH


def test_a_token_that_could_not_be_stored_at_once_does_not_stop_the_run():
    connector = shop([])[0]

    async def broken():
        raise OSError("the database is away")

    connector.keeper = broken
    asyncio.run(connector.keep_now())
