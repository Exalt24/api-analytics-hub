"""Round 14 of the gap review, failure paths: a deck for each store from the figures held now, an order line that stays with its store, the first store's currency,
a start written with punctuation, and a draft being placed while its store is disconnected.
"""

from __future__ import annotations

import asyncio

import pytest
from test_gap11_db import DAY, client, connect, world  # noqa: F401  the fixtures are used by name
from test_gap12_db import empty, sale, shops, stock, with_db
from test_gap13_db import read_and_name
from inventory_fixtures import DSN, admin_rows, needs_db

pytestmark = needs_db

from app.connectors.base import RateLimited  # noqa: E402
from app.inventory import order_store  # noqa: E402
from app.smsgate import tendlc  # noqa: E402


@pytest.mark.parametrize("text", ["Start.", "START!", "Yes.", "unstop"])
def test_a_start_is_a_start_with_punctuation(text):
    assert tendlc.said(text) in tendlc.START_WORDS


def test_a_line_of_a_removed_store_is_not_given_to_another_stores_product(world, client, monkeypatch):
    tenant = world[0]
    empty(tenant)
    main, outlet = connect(tenant, "shopify", "main.myshopify.com"), connect(tenant, "shopify", "outlet.myshopify.com")
    answers = {main: ([stock(1, "Pot", "POT", 10)], [sale(1, 1, 112, 4000)]), outlet: ([stock(2, "Pot", "POT", 10)], [sale(2, 2, 112, 4000)])}
    shops(monkeypatch, answers)
    read_and_name(tenant, client)
    made = client("post", "/api/inventory/orders", json={"supplier": "Acme"}).json()
    assert len(made["lines"]) == 2, made
    assert client("post", "/api/inventory/orders/%s/status" % made["id"], json={"to": "ordered"}).status_code == 200
    assert client("post", "/api/access/connections/%s/disconnect?remove_figures=true" % outlet).status_code == 200
    assert client("post", "/api/inventory/stock").status_code == 200
    owners = "select l.variant_id is null, l.store_account from inventory_purchase_order_line l where l.order_id = %s order by l.store_account nulls first"
    assert [tuple(r) for r in admin_rows(owners, (made["id"],))] == [(False, None), (True, "outlet.myshopify.com")]
    back = connect(tenant, "shopify", "outlet.myshopify.com")
    answers[back] = answers[outlet]
    assert client("post", "/api/inventory/stock").status_code == 200
    given = admin_rows("select c.external_account from inventory_purchase_order_line l join inventory_variant v on v.id = l.variant_id join platform_connection c on c.id = v.connection_id "
                       "where l.order_id = %s order by 1", (made["id"],))
    assert [r[0] for r in given] == ["main.myshopify.com", "outlet.myshopify.com"]


def test_the_first_store_sets_the_currency_once_it_can_be_read(world, client, monkeypatch):
    tenant = world[0]
    empty(tenant)
    main, popup = connect(tenant, "shopify", "main.myshopify.com"), connect(tenant, "shopify", "popup.myshopify.com")
    answers = {main: RateLimited(detail="Shopify 503"), popup: ([stock(2, "Pin", "PIN", 10)], [sale(2, 2, 12, 400, "EUR")])}
    shops(monkeypatch, answers)
    assert client("post", "/api/inventory/stock").status_code == 200
    answers[main] = ([stock(1, "Cap", "CAP", 10)], [sale(1, 1, 112, 4000, "USD")])
    read = client("post", "/api/inventory/stock").json()
    assert read["store"] == "main.myshopify.com" and "it sells in EUR and the plan is in USD" in " ".join(read["not_read"]), read
    assert [r[0] for r in admin_rows("select sku from inventory_plan_line where tenant_id = %s", (tenant,))] == ["CAP"]
    again = client("post", "/api/inventory/stock").json()
    assert again["store"] == "main.myshopify.com", again


def test_a_draft_being_placed_is_left_as_it_is_by_a_disconnect(world, client, monkeypatch):
    tenant = world[0]
    empty(tenant)
    one = connect(tenant, "shopify", "solo.myshopify.com")
    shops(monkeypatch, {one: ([stock(3, "Jar", "JAR", 10)], [sale(3, 3, 112, 4000)])})
    read_and_name(tenant, client)
    made = client("post", "/api/inventory/orders", json={"supplier": "Acme"}).json()

    async def go(db):
        async with db.tenant(tenant) as placing:
            await placing.fetchrow("select inventory_po_move($1, 'ordered', 'person', null, null, null)", made["id"])

            async def leave():
                async with db.tenant(tenant) as other:
                    return await order_store.drop_draft_lines(other, one, "someone")

            disconnect = asyncio.create_task(leave())
            await asyncio.sleep(0.5)
            assert not disconnect.done(), "the disconnect waits for the order being placed"
        return await disconnect

    assert with_db(go) == 0
    assert admin_rows("select status from inventory_purchase_order where id = %s", (made["id"],))[0][0] == "ordered"
    assert admin_rows("select count(*) from inventory_purchase_order_line where order_id = %s", (made["id"],))[0][0] == 1