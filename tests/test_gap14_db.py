"""Round 14 of the gap review, failure paths: a deck for each store from the figures held now, an order line that stays with its store, the first store's currency,
a start written with punctuation, and a draft being placed while its store is disconnected.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest
from test_gap11_db import DAY, client, connect, world  # noqa: F401  the fixtures are used by name
from test_gap12_db import empty, sale, shops, stock, with_db
from test_gap13_db import lines, read_and_name
from inventory_fixtures import DSN, admin_rows, needs_db

pytestmark = needs_db
ROOT = Path(__file__).resolve().parents[1]

from app.automations import tools  # noqa: E402
from app.connectors import klaviyo_fake  # noqa: E402
from app.connectors.base import RateLimited  # noqa: E402
from app.connectors.klaviyo_fake import FakeKlaviyo  # noqa: E402
from app.orchestration.errors import AuthError  # noqa: E402
from app.orchestration.klaviyo import KlaviyoClient  # noqa: E402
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

    assert with_db(go) == (0, 0)  # no line taken off and no draft cancelled
    assert admin_rows("select status from inventory_purchase_order where id = %s", (made["id"],))[0][0] == "ordered"
    assert admin_rows("select count(*) from inventory_purchase_order_line where order_id = %s", (made["id"],))[0][0] == 1

def test_a_product_deleted_in_the_shop_is_said_so_on_its_order(world, client, monkeypatch):
    tenant = world[0]
    empty(tenant)
    one = connect(tenant, "shopify", "del.myshopify.com")
    answers = {one: ([stock(4, "Lid", "LID", 10)], [sale(4, 4, 112, 4000)])}
    shops(monkeypatch, answers)
    read_and_name(tenant, client)
    made = client("post", "/api/inventory/orders", json={"supplier": "Acme"}).json()
    assert made["lines"][0]["gone"] is False, made
    answers[one] = ([stock(5, "Cup", "CUP", 10)], [])
    assert client("post", "/api/inventory/stock").status_code == 200
    assert client("get", "/api/inventory/orders/%s" % made["id"]).json()["lines"][0]["gone"] is True


def test_products_read_before_they_named_their_store_leave_with_the_only_store(world, client, monkeypatch):
    tenant = world[0]
    empty(tenant)
    one = connect(tenant, "shopify", "old.myshopify.com")
    shops(monkeypatch, {one: ([stock(6, "Tin", "TIN", 10)], [sale(6, 6, 112, 4000)])})
    read_and_name(tenant, client)
    for table in ("inventory_variant", "inventory_order_line"):
        admin_rows("update %s set connection_id = null where tenant_id = %%s" % table, (tenant,))
    assert client("post", "/api/access/connections/%s/disconnect?remove_figures=true" % one).status_code == 200
    assert admin_rows("select count(*) from inventory_variant where tenant_id = %s", (tenant,))[0][0] == 0


def test_the_dashboard_names_each_platform_as_the_access_page_does():
    registry = (ROOT / "app" / "connectors" / "registry.py").read_text(encoding="utf-8")
    shown = (ROOT / "web" / "lib" / "platforms.ts").read_text(encoding="utf-8")
    assert dict(re.findall(r'platform="([a-z0-9_]+)",\s*\n\s*label="([^"]+)"', registry)) == dict(re.findall(r'^  ([a-z0-9_]+): "([^"]+)",$', shown, re.M))


def test_a_klaviyo_key_is_tried_when_it_is_saved():
    with FakeKlaviyo() as server:
        with pytest.raises(AuthError):
            KlaviyoClient("not-the-key", server.url).check_key()
        KlaviyoClient(klaviyo_fake.API_KEY, server.url).check_key()


def test_an_ad_account_id_is_taken_as_the_access_page_shows_it():
    typed = {"access_token": "t", "ad_account_id": "act_1111"}
    assert tools.clean(tools.TOOLS["meta_ads"], typed)["ad_account_id"] == "1111"


def test_a_product_added_again_takes_its_open_order_line(world, client, monkeypatch):
    tenant = world[0]
    empty(tenant)
    one = connect(tenant, "shopify", "relist.myshopify.com")
    answers = {one: ([stock(7, "Mop", "MOP", 10)], [sale(7, 7, 112, 4000)])}
    shops(monkeypatch, answers)
    read_and_name(tenant, client)
    made = client("post", "/api/inventory/orders", json={"supplier": "Acme"}).json()
    assert client("post", "/api/inventory/orders/%s/status" % made["id"], json={"to": "ordered"}).status_code == 200
    answers[one] = ([stock(8, "Mop", "MOP", 10)], [sale(8, 8, 112, 4000)])
    assert client("post", "/api/inventory/stock").status_code == 200
    assert client("get", "/api/inventory/orders/%s" % made["id"]).json()["lines"][0]["gone"] is False
    assert lines(tenant)[0][2] is False, "the goods are already on order"


def test_a_store_in_another_currency_leaves_when_the_first_is_back(world, client, monkeypatch):
    tenant = world[0]
    empty(tenant)
    main, popup = connect(tenant, "shopify", "base.myshopify.com"), connect(tenant, "shopify", "side.myshopify.com")
    answers = {main: ([stock(9, "Bag", "BAG", 10)], [sale(9, 9, 112, 4000, "USD")]), popup: ([stock(10, "Peg", "PEG", 10)], [sale(10, 10, 112, 400, "EUR")])}
    shops(monkeypatch, answers)
    assert client("post", "/api/inventory/stock").status_code == 200
    admin_rows("update platform_connection set status = 'revoked' where id = %s", (main,))
    assert client("post", "/api/inventory/stock").status_code == 200
    admin_rows("update platform_connection set status = 'active' where id = %s", (main,))
    assert client("post", "/api/inventory/stock").status_code == 200
    assert [r[0] for r in admin_rows("select sku from inventory_variant where tenant_id = %s and gone_at is null order by 1", (tenant,))] == ["BAG"]
