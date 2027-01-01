"""The twelfth sweep's failure paths, against real Postgres: a stalled ad account, two stores sharing ad and website figures, a receipt taken back after the stock was read,
a cost in another currency, a mistaken store removed with its products, every store's stock read, a supplier saved twice, and two plans made at once.

Like the other database suites this drops and recreates the `public` schema of ANALYTICS_TEST_DSN, so aim it at a scratch database.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone

import pytest

from test_gap11_db import DAY, client, connect, order_with_two_lines, part, run, sql, world  # noqa: F401  the fixtures are used by name
from inventory_fixtures import DSN, admin_rows, needs_db

pytestmark = needs_db

import psycopg  # noqa: E402

from app.connectors.base import AuthExpired, ConnectorError  # noqa: E402
from app.db import Database  # noqa: E402
from app.inventory import store  # noqa: E402
from app.inventory.reader import OrderLine, VariantStock  # noqa: E402
from app.report.service import combine_ads, load_inputs  # noqa: E402

TODAY = datetime.now(timezone.utc).date()


def with_db(work):
    async def go():
        db = Database(DSN, max_size=3)
        await db.connect()
        try:
            return await work(db)
        finally:
            await db.close()

    return run(go())


def stock(number: int, title: str, sku: str, available: int, cost: int | None = None, currency: str | None = None):
    from app.inventory.reader import LocationLevel

    return VariantStock(variant_gid="gid://shopify/ProductVariant/%d" % number, inventory_item_gid=None, product_gid=None, product_title=title, variant_title="", sku=sku,
                        tracked=True, unit_cost_minor=cost, currency=currency, levels=(LocationLevel("l", "Shop", available, available, 0, 0),))


def sale(number: int, variant: int, units: int, money: int, currency: str = "USD") -> OrderLine:
    return OrderLine("gid://shopify/Order/%d" % number, "gid://shopify/LineItem/%d" % number, "gid://shopify/ProductVariant/%d" % variant, None,
                     TODAY - timedelta(days=2), units, money, currency)


def empty(tenant: str) -> None:
    for table in ("inventory_plan_run", "inventory_order_line", "inventory_variant", "inventory_supplier"):  # purchase orders stay: their history is append only
        admin_rows("delete from %s where tenant_id = %%s" % table, (tenant,))
    admin_rows("delete from platform_connection where tenant_id = %s", (tenant,))


# ------------------------------------------------------------------------------------------------------- the report

def test_an_ad_account_that_stopped_does_not_take_the_others_spend_with_it():
    stalled = []
    got, note = combine_ads([part("meta", range(31), 100, covered=[(0, 31)]), part("google_ads", [0, 1, 2, 3], 20, covered=[(0, 4)])], DAY, DAY + timedelta(days=31), stalled)
    assert sum(r["value_numeric"] for r in got.rows) == 3100 and got.label == "meta" and got.platforms == ("meta",)
    assert stalled == ["Ad figures leave out google_ads, which has figures for only 4 days of October (the last is 4 October)."]
    assert stalled[0] in note
    got, note = combine_ads([part("meta", range(31), 100, covered=[(0, 31)]), part("google_ads", [], 0)], DAY, DAY + timedelta(days=31))
    assert got.label == "meta" and "google_ads, which has no figures for October" in note
    late = combine_ads([part("meta", range(31), 100, covered=[(0, 31)]), part("google_ads", range(29), 20, covered=[(0, 29)])], DAY, DAY + timedelta(days=31))[0]
    assert late.platforms == ("google_ads", "meta"), "two days behind is an ordinary late sync"


def test_with_two_stores_ads_and_website_stay_out_unless_one_is_named(world):
    tenant = world[0]
    empty(tenant)
    big, small = connect(tenant, "shopify", "Big"), connect(tenant, "shopify", "Small")
    ads, site = connect(tenant, "meta", "Ads"), connect(tenant, "ga4", "Big site")
    admin_rows("insert into metric_snapshot (tenant_id, connection_id, metric_key, observed_on, value_numeric, currency, synced_at) values (%s, %s, 'ad_spend', '2026-10-02', 3100000, 'USD', now())",
               (tenant, ads))

    inputs = with_db(lambda db: load_inputs(db, tenant, 2026, 10, small))
    assert inputs.paid is None and inputs.web is None and inputs.search is None
    assert inputs.notes == ("Ad and website figures are left out: this account has 2 stores, and these figures cannot be told apart by store.",)
    named = with_db(lambda db: load_inputs(db, tenant, 2026, 10, big, site, ads))
    assert named.web.label == "Big site" and [r["value_numeric"] for r in named.paid.rows] == [3100000]
    empty(tenant)


# ------------------------------------------------------------------------------------------------------- stock

def test_taking_back_a_receipt_older_than_the_stock_read_leaves_the_shelf_as_read(world):
    tenant = world[0]
    empty(tenant)
    vid = str(admin_rows("insert into inventory_variant (tenant_id, variant_gid, product_title, variant_title, sku, tracked) values (%s, 'gid://shopify/ProductVariant/9', 'Tee', '', 'TEE', true) returning id",
                         (tenant,))[0][0])
    oid, (line, _) = order_with_two_lines(tenant)
    admin_rows("update inventory_purchase_order_line set variant_id = %s where id = %s", (vid, line))
    sql(tenant, "select (inventory_po_receive(%s::uuid, %s, 10, false, 'test')).status", oid, line)
    admin_rows("insert into inventory_snapshot (tenant_id, variant_id, observed_on, available, synced_at) values (%s, %s, %s, 20, now() + interval '1 second')", (tenant, vid, TODAY))

    async def available(db):
        async with db.tenant(tenant) as conn:
            inputs, _ = await store.load_inputs(conn, TODAY, store.PlanParams())
        return inputs[0].available

    assert with_db(available) == 20
    sql(tenant, "select (inventory_po_correct(%s::uuid, %s, 10, 10, 'test')).status", oid, line)
    assert with_db(available) == 20, "the receipt it undoes was before the read, so the shelf never held those goods"
    dated = admin_rows("select (c.detail ->> 'receipt_at')::timestamptz = e.created_at from inventory_po_event c join inventory_po_event e on e.id = (c.detail ->> 'receipt_id')::bigint "
                       "where c.order_id = %s", (oid,))
    assert [r[0] for r in dated] == [True]
    empty(tenant)


def test_what_is_taken_back_comes_off_the_latest_receipts_still_standing(world):
    tenant = world[0]
    oid, (line, _) = order_with_two_lines(tenant)
    for units in (6, 3):
        sql(tenant, "select (inventory_po_receive(%s::uuid, %s, %s, false, 'test')).status", oid, line, units)
    correct = "select (inventory_po_correct(%s::uuid, %s, %s, %s, 'test')).status"
    sql(tenant, correct, oid, line, 5, 9)
    sql(tenant, correct, oid, line, 2, 4)
    events = admin_rows("select (detail ->> 'quantity')::int, (detail ->> 'total_received')::int, detail ->> 'receipt_id' from inventory_po_event "
                        "where order_id = %s and kind = 'receipt' order by id", (oid,))
    six, three = [r for r in admin_rows("select id from inventory_po_event where order_id = %s and kind = 'receipt' and (detail ->> 'quantity')::int > 0 order by id", (oid,))]
    assert [(q, total, None if rid is None else int(rid)) for q, total, rid in events] == [
        (6, 6, None), (3, 9, None), (-3, 6, three[0]), (-2, 4, six[0]), (-2, 2, six[0])]
    empty(tenant)


def test_a_cost_in_another_currency_does_not_rename_the_sales(world):
    tenant = world[0]
    empty(tenant)

    async def plan(db):
        async with db.tenant(tenant) as conn:
            ids = await store.upsert_variants(conn, tenant, [stock(1, "Cap", "CAP", 0), stock(2, "Tee", "TEE", 0, 2500, "CNY")])
            await store.save_snapshots(conn, tenant, TODAY, [stock(1, "Cap", "CAP", 0), stock(2, "Tee", "TEE", 0)], ids)
            await store.replace_order_lines(conn, tenant, TODAY - timedelta(days=120), TODAY, [sale(1, 1, 30, 120000), sale(2, 2, 30, 120000)], ids)
            supplier = await store.upsert_supplier(conn, tenant, name="Shenzhen Co", lead_time_days=30)
            await store.assign_many(conn, supplier, list(ids.values()), moq=None, pack_size=None, unit_cost_minor=None, currency=None)
            await store.make_plan(conn, tenant, TODAY)

    with_db(plan)
    lines = admin_rows("select sku, trim(currency), trim(cost_currency) from inventory_plan_line where tenant_id = %s order by sku", (tenant,))
    assert [tuple(r) for r in lines] == [("CAP", "USD", None), ("TEE", "USD", "CNY")]
    assert sql(tenant, "select trim((inventory_po_create_from_plan('Shenzhen Co', 'test')).currency)")[0] == "CNY"
    costs = admin_rows("select l.sku, l.unit_cost_minor, trim(l.currency) from inventory_purchase_order_line l join inventory_purchase_order o on o.id = l.order_id "
                       "where o.tenant_id = %s and o.supplier_name = 'Shenzhen Co' order by l.sku", (tenant,))
    assert [tuple(r) for r in costs] == [("CAP", None, None), ("TEE", 2500, "CNY")]

    sql(tenant, "select (inventory_po_move(id, 'cancelled', 'test')).status from inventory_purchase_order where status = 'draft' and supplier_name = 'Shenzhen Co'")
    admin_rows("update inventory_plan_line set unit_cost_minor = 100, cost_currency = 'USD' where tenant_id = %s and sku = 'CAP'", (tenant,))
    with pytest.raises(psycopg.Error, match="more than one currency \\(CNY, USD\\)"):
        sql(tenant, "select (inventory_po_create_from_plan('Shenzhen Co', 'test')).status")
    empty(tenant)


def test_saving_a_supplier_again_keeps_its_spread_and_note(world, client):
    tenant = world[0]
    empty(tenant)

    async def add(db):
        async with db.tenant(tenant) as conn:
            await store.upsert_supplier(conn, tenant, name="Acme", lead_time_days=21, lead_time_sd_days=8.0, note="ships late in Q1")

    with_db(add)
    assert client("post", "/api/inventory/suppliers", json={"name": "Acme", "lead_time_days": 14}).status_code == 200
    assert [tuple(r) for r in admin_rows("select lead_time_days, lead_time_sd_days, note from inventory_supplier where tenant_id = %s", (tenant,))] == [(14, 8.0, "ships late in Q1")]
    refused = client("post", "/api/inventory/suppliers", json={"name": "Acme", "lead_time_days": 400})
    assert refused.status_code == 422, refused.text
    empty(tenant)


def test_two_plans_made_at_the_same_moment_both_succeed(world):
    tenant = world[0]
    empty(tenant)

    async def twice(db):
        import asyncio

        async with db.tenant(tenant) as conn:
            ids = await store.upsert_variants(conn, tenant, [stock(1, "Cap", "CAP", 5)])
            await store.save_snapshots(conn, tenant, TODAY, [stock(1, "Cap", "CAP", 5)], ids)

        async def one():
            async with db.tenant(tenant) as conn:
                await store.make_plan(conn, tenant, TODAY)

        for _ in range(5):
            await asyncio.gather(one(), one())

    with_db(twice)
    assert admin_rows("select count(*) from inventory_plan_run where tenant_id = %s", (tenant,))[0][0] == 1
    empty(tenant)


class Shop:
    """A stand-in for one store's reader and connector."""

    def __init__(self, answers):
        self.answers = answers

    async def read_variants(self):
        if isinstance(self.answers, Exception):
            raise self.answers
        return self.answers[0]

    async def read_order_lines(self, start, end):
        return self.answers[1], len(self.answers[1])

    async def aclose(self):
        pass


def shops(monkeypatch, by_id):
    from app.api import inventory

    async def connector(worker_db, tenant_id, connection_id):
        return Shop(by_id[connection_id])

    monkeypatch.setattr(inventory.stored, "stored_connector", connector)
    monkeypatch.setattr(inventory, "ShopifyInventoryReader", lambda shop: shop)


def test_every_store_is_read_and_one_that_cannot_be_is_named_and_keeps_what_it_had(world, client, monkeypatch):
    tenant = world[0]
    empty(tenant)
    one, two = connect(tenant, "shopify", "one.myshopify.com"), connect(tenant, "shopify", "two.myshopify.com")
    answers = {one: ([stock(1, "Cap", "CAP", 3)], [sale(1, 1, 2, 4000)]), two: ([stock(2, "Tee", "TEE", 8)], [sale(2, 2, 1, 2000)])}
    shops(monkeypatch, answers)
    got = client("post", "/api/inventory/stock")
    assert got.status_code == 200, got.text
    assert got.json()["store"] == "one.myshopify.com and two.myshopify.com" and got.json()["variants"] == 2 and got.json()["not_read"] == []

    answers[two] = ConnectorError("the store did not answer")
    got = client("post", "/api/inventory/stock").json()
    assert got["store"] == "one.myshopify.com" and "two.myshopify.com could not be read" in got["not_read"][0]
    assert admin_rows("select count(*) from inventory_order_line where tenant_id = %s", (tenant,))[0][0] == 2, "the unread store keeps its sales"

    answers[two] = ([stock(2, "Tee", "TEE", 8)], [sale(2, 2, 1, 2000, "EUR")])
    got = client("post", "/api/inventory/stock").json()
    assert got["not_read"] == ["two.myshopify.com was not read: it sells in EUR and the plan is in USD."]

    gone = client("post", "/api/access/connections/%s/disconnect?remove_figures=true" % two)
    assert gone.json()["figures_kept"] is False
    assert [r[0] for r in admin_rows("select sku from inventory_variant where tenant_id = %s", (tenant,))] == ["CAP"]
    assert [r[0] for r in admin_rows("select sku from inventory_plan_line where tenant_id = %s", (tenant,))] == ["CAP"]
    assert admin_rows("select count(*) from inventory_order_line where tenant_id = %s", (tenant,))[0][0] == 1

    kept = client("post", "/api/access/connections/%s/disconnect" % one)
    assert kept.json()["figures_kept"] is True, "a store with only its stock read still has figures to keep"
    assert [r[0] for r in admin_rows("select sku from inventory_variant where tenant_id = %s", (tenant,))] == ["CAP"]
    empty(tenant)


def test_a_store_that_raised_a_stock_alert_can_still_be_removed_with_its_figures(world, client, monkeypatch):
    tenant = world[0]
    empty(tenant)
    one = connect(tenant, "shopify", "one.myshopify.com")
    shops(monkeypatch, {one: ([stock(1, "Cap", "CAP", 1)], [sale(1, 1, 5, 4000)])})
    assert client("post", "/api/inventory/stock").status_code == 200
    variant = admin_rows("select id from inventory_variant where tenant_id = %s", (tenant,))[0][0]
    alert = admin_rows("insert into inventory_alert (tenant_id, variant_id, kind, event_ref, as_of, detail) values (%s, %s, 'out_of_stock', 'cycle-1', %s, '{}') returning id", (tenant, variant, TODAY))[0][0]
    admin_rows("insert into inventory_alert_outbox (event_id, tenant_id, idempotency_key, payload) values (%s, %s, %s, '{}')", (alert, tenant, "gap12-%s" % uuid.uuid4()))
    with pytest.raises(psycopg.Error, match="append only"):
        admin_rows("delete from inventory_alert where id = %s", (alert,))
    got = client("post", "/api/access/connections/%s/disconnect?remove_figures=true" % one)
    assert got.status_code == 200, got.text
    assert admin_rows("select count(*) from inventory_alert where tenant_id = %s", (tenant,))[0][0] == 0
    assert admin_rows("select count(*) from inventory_alert_outbox where tenant_id = %s", (tenant,))[0][0] == 0
    empty(tenant)


def test_the_plan_holds_only_what_a_connected_store_still_sells_and_says_which_store(world, client, monkeypatch):
    tenant = world[0]
    empty(tenant)
    one, two = connect(tenant, "shopify", "bakery.myshopify.com"), connect(tenant, "shopify", "outlet.myshopify.com")
    answers = {one: ([stock(1, "Loaf", "LOAF", 3), stock(2, "Rye", "RYE", 4)], []), two: ([stock(3, "Loaf", "LOAF", 30)], [])}
    shops(monkeypatch, answers)
    plan = "select product_title from inventory_plan_line where tenant_id = %s order by product_title"
    assert client("post", "/api/inventory/stock").json()["variants"] == 3
    assert [r[0] for r in admin_rows(plan, (tenant,))] == ["Loaf (bakery)", "Loaf (outlet)", "Rye (bakery)"]
    assert [p["product_title"] for p in client("get", "/api/inventory/suppliers").json()["products"]] == ["Loaf (bakery)", "Loaf (outlet)", "Rye (bakery)"]

    answers[one] = ([stock(1, "Loaf", "LOAF", 3)], [])
    assert client("post", "/api/inventory/stock").json()["variants"] == 2
    assert [r[0] for r in admin_rows(plan, (tenant,))] == ["Loaf (bakery)", "Loaf (outlet)"], "Rye was deleted in the shop"

    assert client("post", "/api/access/connections/%s/disconnect" % two).json()["figures_kept"] is True
    assert [r[0] for r in admin_rows(plan, (tenant,))] == ["Loaf"], "a closed store is not ordered for, and one store needs no name"
    assert admin_rows("select count(*) from inventory_variant where tenant_id = %s", (tenant,))[0][0] == 3, "their figures are kept"

    answers[one] = ([stock(1, "Loaf", "LOAF", 3), stock(2, "Rye", "RYE", 9)], [])
    assert client("post", "/api/inventory/stock").status_code == 200
    assert [r[0] for r in admin_rows(plan, (tenant,))] == ["Loaf", "Rye"], "a product that comes back is planned again"
    empty(tenant)


def test_a_supplier_is_found_in_any_letter_case_and_a_product_can_be_taken_off(world, client):
    tenant = world[0]
    empty(tenant)

    async def add(db):
        async with db.tenant(tenant) as conn:
            ids = await store.upsert_variants(conn, tenant, [stock(1, "Cap", "CAP", 5)])
            await store.save_snapshots(conn, tenant, TODAY, [stock(1, "Cap", "CAP", 5)], ids)
            return list(ids.values())[0]

    cap = with_db(add)
    assert client("post", "/api/inventory/suppliers", json={"name": "Flour Mill", "lead_time_days": 5, "products": [cap]}).status_code == 200
    again = client("post", "/api/inventory/suppliers", json={"name": "flour mill", "lead_time_days": 14})
    assert again.json()["name"] == "Flour Mill"
    assert [tuple(r) for r in admin_rows("select name, lead_time_days from inventory_supplier where tenant_id = %s", (tenant,))] == [("Flour Mill", 14)]

    got = client("post", "/api/inventory/suppliers/clear", json={"products": [cap]})
    assert got.status_code == 200 and got.json() == {"products": 1}, got.text
    assert admin_rows("select supplier_id from inventory_variant where tenant_id = %s", (tenant,))[0][0] is None
    assert admin_rows("select status from inventory_plan_line where tenant_id = %s", (tenant,))[0][0] == "no_supplier"
    assert client("post", "/api/inventory/suppliers/clear", json={"products": [cap]}).json() == {"products": 0}
    assert client("post", "/api/inventory/suppliers/clear", json={"products": []}).status_code == 422
    empty(tenant)


def test_when_no_store_can_be_read_every_one_is_named_with_its_own_reason(world, client, monkeypatch):
    tenant = world[0]
    empty(tenant)
    one, two = connect(tenant, "shopify", "one.myshopify.com"), connect(tenant, "shopify", "two.myshopify.com")
    answers = {one: ConnectorError("the store did not answer"), two: AuthExpired("the token was refused")}
    shops(monkeypatch, answers)

    got = client("post", "/api/inventory/stock")

    assert got.status_code == 424, got.text
    said = got.json()["detail"]
    assert "The stock of one.myshopify.com could not be read: the store did not answer." in said
    assert "The stock of two.myshopify.com could not be read: the token was refused. The store's token needs to read products" in said, said
    empty(tenant)


def test_stores_disconnected_while_they_were_being_read_are_named(world, client, monkeypatch):
    tenant = world[0]
    empty(tenant)
    one, two = connect(tenant, "shopify", "one.myshopify.com"), connect(tenant, "shopify", "two.myshopify.com")
    answers = {one: ([stock(1, "Cap", "CAP", 3)], [sale(1, 1, 2, 4000)]), two: ([stock(2, "Tee", "TEE", 8)], [sale(2, 2, 1, 2000)])}
    from app.api import inventory

    class Vanishing(Shop):
        async def read_order_lines(self, start, end):
            admin_rows("delete from platform_connection where id = any(%s::uuid[])", ([one, two],))
            return await super().read_order_lines(start, end)

    async def connector(worker_db, tenant_id, connection_id):
        return (Vanishing if connection_id == two else Shop)(answers[connection_id])

    monkeypatch.setattr(inventory.stored, "stored_connector", connector)
    monkeypatch.setattr(inventory, "ShopifyInventoryReader", lambda shop: shop)

    got = client("post", "/api/inventory/stock")

    assert got.status_code == 409, got.text
    assert got.json()["detail"] == "one.myshopify.com and two.myshopify.com were disconnected while they were being read, so nothing was stored."
    empty(tenant)

