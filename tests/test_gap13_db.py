"""The thirteenth sweep's failure paths, against real Postgres: a plan worked out again without a new stock read, an ad account added lately, the plan command, a store
removed and connected again, a store in another currency while the first is down, the command line read beside a second store, an outage, and a store removed mid read.

Like the other database suites this drops and recreates the `public` schema of ANALYTICS_TEST_DSN, so aim it at a scratch database.
"""
from __future__ import annotations

from datetime import timedelta

from test_gap11_db import DAY, client, connect, part, world  # noqa: F401  the fixtures are used by name
from test_gap12_db import TODAY, Shop, empty, sale, shops, stock, with_db
from inventory_fixtures import admin_rows, needs_db

pytestmark = needs_db

from app import messaging_inbound  # noqa: E402
from app.connectors.base import AuthExpired, RateLimited  # noqa: E402
from app.smsgate import tendlc  # noqa: E402
from app.inventory import store, sync  # noqa: E402
from app.report.service import combine_ads  # noqa: E402


def read_and_name(tenant: str, client, units: int = 112) -> None:
    """A stock read, then a supplier named for everything that was read."""
    assert client("post", "/api/inventory/stock").status_code == 200
    ids = [str(r[0]) for r in admin_rows("select id from inventory_variant where tenant_id = %s", (tenant,))]
    assert client("post", "/api/inventory/suppliers", json={"name": "Acme", "lead_time_days": 14, "products": ids}).status_code == 200


def lines(tenant: str) -> list[tuple]:
    return [tuple(r) for r in admin_rows("select sku, velocity, needs_reorder, suggested_qty from inventory_plan_line where tenant_id = %s order by sku", (tenant,))]


def test_days_after_the_last_stock_read_are_not_counted_as_days_without_sales(world, client, monkeypatch):
    tenant = world[0]
    empty(tenant)
    one = connect(tenant, "shopify", "one.myshopify.com")
    shops(monkeypatch, {one: ([stock(1, "Tee", "TEE", 10)], [sale(1, 1, 112, 4000)])})
    read_and_name(tenant, client)
    before = lines(tenant)
    assert before[0][1] == 4 and before[0][2] is True

    async def later(db):
        async with db.tenant(tenant) as conn:
            await store.make_plan(conn, tenant, TODAY + timedelta(days=14))

    with_db(later)
    newest = admin_rows("select l.velocity, l.needs_reorder, l.suggested_qty, l.stock_read_on from inventory_plan_line l join inventory_plan_run r on r.id = l.run_id "
                        "where l.tenant_id = %s order by r.as_of desc limit 1", (tenant,))[0]
    assert (newest[0], newest[1], newest[2]) == before[0][1:]
    assert newest[3] == TODAY
    empty(tenant)


def test_an_ad_account_added_lately_does_not_cut_the_month_before_to_a_few_days():
    old = part("meta", range(-30, 31), 100, covered=[(-30, 31)])
    new = part("google_ads", range(-4, 31), 20, covered=[(-4, 31)])
    got, note = combine_ads([old, new], DAY - timedelta(days=30), DAY + timedelta(days=31))
    assert min(r["observed_on"] for r in got.rows) == DAY, "the month before is left out whole, not shown as four days of it"
    assert "Ad figures are not compared with September: google_ads has figures for only 4 days of it." in note
    steady = combine_ads([old, part("google_ads", range(-29, 31), 20, covered=[(-29, 31)])], DAY - timedelta(days=30), DAY + timedelta(days=31))
    assert min(r["observed_on"] for r in steady[0].rows) == DAY - timedelta(days=29) and "not compared" not in (steady[1] or "")


def test_an_order_keeps_its_goods_when_the_store_is_removed_and_connected_again(world, client, monkeypatch):
    tenant = world[0]
    empty(tenant)
    answers = {}
    shops(monkeypatch, answers)
    read = ([stock(1, "Tee", "TEE", 10)], [sale(1, 1, 112, 4000)])
    one = connect(tenant, "shopify", "one.myshopify.com")
    answers[one] = read
    read_and_name(tenant, client)
    made = client("post", "/api/inventory/orders", json={"supplier": "Acme"}).json()
    assert client("post", "/api/inventory/orders/%s/status" % made["id"], json={"to": "ordered"}).status_code == 200
    assert client("post", "/api/access/connections/%s/disconnect?remove_figures=true" % one).status_code == 200
    again = connect(tenant, "shopify", "one.myshopify.com")
    answers[again] = read
    read_and_name(tenant, client)
    assert admin_rows("select count(*) from inventory_purchase_order_line where order_id = %s and variant_id is not null", (made["id"],))[0][0] == 1
    assert lines(tenant)[0][2] is False, "the goods are already on order"
    admin_rows("update inventory_purchase_order_line set variant_id = null where tenant_id = %s", (tenant,))
    empty(tenant)


def test_a_store_in_another_currency_stays_out_while_the_first_cannot_be_reached(world, client, monkeypatch):
    tenant = world[0]
    empty(tenant)
    usa, europe = connect(tenant, "shopify", "usa.myshopify.com"), connect(tenant, "shopify", "europe.myshopify.com")
    answers = {usa: ([stock(1, "Tee", "TEE", 1)], [sale(1, 1, 40, 4000)]), europe: ([stock(2, "Poster", "POS", 1)], [sale(2, 2, 40, 4000, "EUR")])}
    shops(monkeypatch, answers)
    assert client("post", "/api/inventory/stock").status_code == 200
    answers[usa] = RateLimited(detail="Shopify 503")
    got = client("post", "/api/inventory/stock")
    assert got.status_code == 424 and got.json()["detail"] == (
        "The stock of usa.myshopify.com could not be read: the store did not answer. Try again in a few minutes. "
        "europe.myshopify.com was not read: it sells in EUR and the plan is in USD."), got.text
    assert [r[0] for r in admin_rows("select distinct trim(currency) from inventory_order_line where tenant_id = %s", (tenant,))] == ["USD"]
    answers[usa] = AuthExpired("access token rejected")
    assert "token needs to read products" in client("post", "/api/inventory/stock").json()["detail"]
    empty(tenant)


def test_the_command_line_read_of_one_store_leaves_the_other_stores_sales_and_drops_what_was_deleted(world, client, monkeypatch):
    tenant = world[0]
    empty(tenant)
    main, outlet = connect(tenant, "shopify", "main.myshopify.com"), connect(tenant, "shopify", "outlet.myshopify.com")
    shops(monkeypatch, {main: ([stock(1, "Tee", "TEE", 5), stock(2, "Mug", "MUG", 5)], [sale(1, 1, 3, 100)]), outlet: ([stock(3, "Poster", "POS", 5)], [sale(3, 3, 4, 100)])})
    assert client("post", "/api/inventory/stock").status_code == 200

    reader = Shop(([stock(1, "Tee", "TEE", 5)], [sale(1, 1, 3, 100)]))
    reader.shop_domain, reader.api_calls = "main.myshopify.com", 2

    async def command(db):
        return await sync.sync_tenant(db, tenant, reader, today=TODAY)

    assert with_db(command).variants == 1
    assert admin_rows("select sum(quantity) from inventory_order_line where tenant_id = %s", (tenant,))[0][0] == 7
    assert [r[0] for r in admin_rows("select sku from inventory_variant where tenant_id = %s and gone_at is not null", (tenant,))] == ["MUG"]
    empty(tenant)


def test_a_store_removed_while_it_is_being_read_leaves_the_others_stored(world, client, monkeypatch):
    tenant = world[0]
    empty(tenant)
    one, two = connect(tenant, "shopify", "one.myshopify.com"), connect(tenant, "shopify", "two.myshopify.com")

    class Vanishing(Shop):
        async def read_order_lines(self, start, end):
            admin_rows("delete from platform_connection where id = %s", (two,))
            return await super().read_order_lines(start, end)

    from app.api import inventory

    async def connector(worker_db, tenant_id, connection_id):
        if connection_id == two:
            return Vanishing(([stock(2, "Tee", "TEE", 8)], [sale(2, 2, 1, 2000)]))
        return Shop(([stock(1, "Cap", "CAP", 3)], [sale(1, 1, 2, 4000)]))

    monkeypatch.setattr(inventory.stored, "stored_connector", connector)
    monkeypatch.setattr(inventory, "ShopifyInventoryReader", lambda shop: shop)
    got = client("post", "/api/inventory/stock")
    assert got.status_code == 200, got.text
    assert got.json()["store"] == "one.myshopify.com" and got.json()["not_read"] == ["two.myshopify.com was disconnected while it was being read."]
    empty(tenant)


def test_a_stop_is_a_stop_with_punctuation_or_in_the_rules_other_words():
    for reply in ("Stop.", "STOP!", "Opt out", "opt-out", "revoke", " stop ", "Quit."):
        assert tendlc.said(reply) in tendlc.STOP_WORDS, reply
        assert messaging_inbound.keyword(reply) == "stop", reply
    for reply in ("please stop by at 5", "do not stop", "the end of the month"):
        assert tendlc.said(reply) not in tendlc.STOP_WORDS, reply
        assert messaging_inbound.keyword(reply) is None, reply


def test_a_disconnected_stores_products_leave_the_draft_orders(world, client, monkeypatch):
    tenant = world[0]
    empty(tenant)
    one, two = connect(tenant, "shopify", "main.myshopify.com"), connect(tenant, "shopify", "outlet.myshopify.com")
    shops(monkeypatch, {one: ([stock(1, "Mug", "MUG", 10)], [sale(1, 1, 112, 4000)]), two: ([stock(2, "Jam", "JAM", 10)], [sale(2, 2, 112, 4000)])})
    read_and_name(tenant, client)
    made = client("post", "/api/inventory/orders", json={"supplier": "Acme"}).json()
    assert len(made["lines"]) == 2, made
    gone = client("post", "/api/access/connections/%s/disconnect" % two).json()
    assert gone["draft_lines_removed"] == 1 and "draft_orders_cancelled" not in gone, gone
    assert [r[0] for r in admin_rows("select sku from inventory_purchase_order_line where order_id = %s", (made["id"],))] == ["MUG"]
    gone = client("post", "/api/access/connections/%s/disconnect" % one).json()
    assert gone["draft_lines_removed"] == 1 and gone["draft_orders_cancelled"] == 1, gone
    assert admin_rows("select status from inventory_purchase_order where id = %s", (made["id"],))[0][0] == "cancelled"
    empty(tenant)
