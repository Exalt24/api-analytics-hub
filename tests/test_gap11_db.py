"""The eleventh sweep's findings, against real Postgres: ad accounts added together, only shops counted as stores, figures removed with a mistaken connection,
a complaint no rule covers, a decimal comma, a receipt taken back, and stock read and suppliers set from the app.

Like the other database suites this drops and recreates the `public` schema of ANALYTICS_TEST_DSN, so aim it at a scratch database.
"""
from __future__ import annotations

import asyncio
import os
import sys
import uuid
from contextlib import AsyncExitStack
from datetime import date, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

httpx = pytest.importorskip("httpx")
pytest.importorskip("fastapi")
pytest.importorskip("pptx")

from inventory_fixtures import DSN, admin_rows, needs_db  # noqa: E402

pytestmark = needs_db

import psycopg  # noqa: E402

from app.api.auth import generate_key, hash_key  # noqa: E402
from app.automations import receipts  # noqa: E402
from app.db import Database  # noqa: E402
from app.report.service import ReportInputs, combine_ads, load_inputs  # noqa: E402


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(scope="module")
def world():
    tenant = str(uuid.uuid4())
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("drop schema if exists public cascade; create schema public")
        for path in sorted((ROOT / "migrations").glob("*.sql")):
            cur.execute(path.read_text(encoding="utf-8"))
        cur.execute("grant usage on schema public to sync_worker")
        cur.execute("select set_config('app.tenant_id', %s, false)", (tenant,))
        cur.execute("insert into tenant (id, slug, name) values (%s, 'gap11', 'Gap 11')", (tenant,))
    key = generate_key()
    admin_rows("insert into api_key (tenant_id, key_hash, label, role) values (%s, %s, 'test', 'admin')", (tenant, hash_key(key)))
    return tenant, key


@pytest.fixture(scope="module")
def client(world):
    before = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = DSN
    os.environ.setdefault("DASHBOARD_ORIGIN", "http://localhost:3000")
    from app.api.main import app

    loop = asyncio.new_event_loop()
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", timeout=60)
    stack = AsyncExitStack()
    loop.run_until_complete(stack.enter_async_context(app.router.lifespan_context(app)))
    key = world[1]

    def call(method, url, **kw):
        return loop.run_until_complete(getattr(c, method)(url, headers={"Authorization": "Bearer %s" % key}, **kw))

    yield call
    loop.run_until_complete(stack.aclose())
    loop.run_until_complete(c.aclose())
    loop.close()
    if before is None:
        os.environ.pop("DATABASE_URL", None)
    else:
        os.environ["DATABASE_URL"] = before


def connect(tenant: str, platform: str, name: str) -> str:
    return str(admin_rows("insert into platform_connection (tenant_id, platform, external_account, display_name, credentials_enc) values (%s, %s, %s, %s, ''::bytea) returning id",
                          (tenant, platform, name.lower(), name))[0][0])


DAY = date(2026, 10, 1)


def part(platform, days, value, *, currency="USD", covered=(), purchases=None):
    rows = []
    for d in days:
        rows.append({"observed_on": DAY + timedelta(days=d), "metric_key": "ad_spend", "value_numeric": value, "currency": currency})
        if purchases is not None:
            rows.append({"observed_on": DAY + timedelta(days=d), "metric_key": "ad_purchases", "value_numeric": purchases, "currency": None})
    return platform, ReportInputs(platform, rows, [(DAY + timedelta(days=a), DAY + timedelta(days=b)) for a, b in covered])


def test_ad_accounts_are_added_over_the_days_all_of_them_speak_for():
    got, note = combine_ads([part("meta", [0, 1, 2], 100, covered=[(0, 3)], purchases=2), part("meta", [1], 50, covered=[(1, 3)], purchases=1)], DAY, DAY + timedelta(days=10))
    assert note is None and got.platforms == ("meta",)
    spend = {r["observed_on"].day: r["value_numeric"] for r in got.rows if r["metric_key"] == "ad_spend"}
    assert spend == {2: 150, 3: 100}, "the first day was never asked of the second account, so it is not drawn as a full total"
    assert [r["value_numeric"] for r in got.rows if r["metric_key"] == "ad_purchases"] == [3, 2]


def test_mixed_ad_platforms_leave_purchases_out_and_two_currencies_are_never_added():
    got, note = combine_ads([part("meta", [0], 100, covered=[(0, 1)], purchases=2), part("google_ads", [0], 40, covered=[(0, 1)])], DAY, DAY + timedelta(days=5))
    assert "Purchases are left out" in note and [r["value_numeric"] for r in got.rows] == [140]
    none, note = combine_ads([part("meta", [0], 100), part("tiktok", [0], 40, currency="NZD")], DAY, DAY + timedelta(days=5))
    assert none is None and "different currencies" in note


def test_only_shops_are_stores_and_two_ad_accounts_do_not_stop_the_report(world):
    tenant = world[0]
    ids = [connect(tenant, "shopify", "Bakery"), connect(tenant, "meta", "Ads one"), connect(tenant, "meta", "Ads two"), connect(tenant, "square", "Till"),
           connect(tenant, "xero", "Books"), connect(tenant, "ga4", "Site one"), connect(tenant, "ga4", "Site two")]
    for cid, spend in ((ids[1], 1000), (ids[2], 250)):
        admin_rows("insert into metric_snapshot (tenant_id, connection_id, metric_key, observed_on, value_numeric, currency, synced_at) values (%s, %s, 'ad_spend', '2026-10-02', %s, 'USD', now())",
                   (tenant, cid, spend))

    async def go():
        db = Database(DSN, max_size=2)
        await db.connect()
        try:
            return await load_inputs(db, tenant, 2026, 10)
        finally:
            await db.close()

    inputs = run(go())
    assert inputs.label == "Bakery"
    assert [r["value_numeric"] for r in inputs.paid.rows] == [1250]
    assert inputs.web.label == "Site one" and any("Site one only" in n for n in inputs.notes)
    admin_rows("delete from platform_connection where tenant_id = %s", (tenant,))


def test_a_mistaken_connection_can_take_its_figures_with_it(world, client):
    tenant = world[0]
    cid = connect(tenant, "meta", "Someone else")
    admin_rows("insert into metric_snapshot (tenant_id, connection_id, metric_key, observed_on, value_numeric, currency, synced_at) values (%s, %s, 'ad_spend', current_date, 350000, 'USD', now())",
               (tenant, cid))
    got = client("post", "/api/access/connections/%s/disconnect?remove_figures=true" % cid)
    assert got.json() == {"id": cid, "figures_kept": False}
    assert admin_rows("select count(*) from metric_snapshot where connection_id = %s", (cid,))[0][0] == 0


@pytest.mark.parametrize("typed,stored", [("42.50", "42.50"), ("1,234.50", "1234.50"), ("12,345", "12345")])
def test_a_thousands_comma_is_taken(typed, stored):
    assert receipts._corrected({"TOTAL": typed}, None, None, None)[0]["TOTAL"] == stored


@pytest.mark.parametrize("typed", ["42,50", "2,5", "1,23.00"])
def test_a_decimal_comma_is_refused_not_multiplied(typed):
    with pytest.raises(receipts.Refused, match="full stop"):
        receipts._corrected({"TOTAL": typed}, None, None, None)


def order_with_two_lines(tenant: str) -> tuple[str, list[int]]:
    oid = str(uuid.uuid4())
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("select set_config('app.tenant_id', %s, false)", (tenant,))
        cur.execute("insert into inventory_purchase_order (id, tenant_id, supplier_name, created_by) values (%s, %s, 'Acme', 'test')", (oid, tenant))
        lines = []
        for sku in ("A", "B"):
            cur.execute("insert into inventory_purchase_order_line (tenant_id, order_id, sku, description, quantity_ordered) values (%s, %s, %s, %s, 10) returning id", (tenant, oid, sku, sku))
            lines.append(cur.fetchone()[0])
        cur.execute("select (inventory_po_move(%s::uuid, 'ordered', 'test')).status", (oid,))
    return oid, lines


def sql(tenant: str, statement: str, *args):
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("set role app_request")
        cur.execute("select set_config('app.tenant_id', %s, false)", (tenant,))
        cur.execute(statement, args)
        return cur.fetchone()


def state(oid: str):
    return (admin_rows("select status, closed_on from inventory_purchase_order where id = %s", (oid,))[0],
            [r[0] for r in admin_rows("select quantity_received from inventory_purchase_order_line where order_id = %s order by sku", (oid,))])


def test_units_recorded_on_the_wrong_line_can_be_taken_back(world):
    tenant = world[0]
    oid, (a, b) = order_with_two_lines(tenant)
    sql(tenant, "select (inventory_po_receive(%s::uuid, %s, 10, false, 'test')).status", oid, a)
    sql(tenant, "select (inventory_po_receive(%s::uuid, %s, 10, false, 'test')).status", oid, b)
    assert state(oid)[0][0] == "received"
    correct = "select (inventory_po_correct(%s::uuid, %s, %s, %s, 'test')).status"
    assert sql(tenant, correct, oid, a, 4, 10)[0] == "partly_received"
    assert state(oid) == (("partly_received", None), [6, 10])
    with pytest.raises(psycopg.Error, match="while this page was open"):
        sql(tenant, correct, oid, a, 1, 10)
    with pytest.raises(psycopg.Error, match="take back from 1 to 6"):
        sql(tenant, correct, oid, a, 7, 6)
    sql(tenant, correct, oid, a, 6, 6)
    assert sql(tenant, correct, oid, b, 10, 10)[0] == "ordered", "with nothing received the order stands where it did before the first receipt"
    events = admin_rows("select (detail ->> 'quantity')::int from inventory_po_event where order_id = %s and kind = 'receipt' order by id", (oid,))
    assert [e[0] for e in events] == [10, 10, -4, -6, -10]


def test_outside_a_correction_a_received_count_still_never_falls(world):
    tenant = world[0]
    oid, (a, _) = order_with_two_lines(tenant)
    sql(tenant, "select (inventory_po_receive(%s::uuid, %s, 5, false, 'test')).status", oid, a)
    with pytest.raises(psycopg.Error, match="never reduced"):
        sql(tenant, "update inventory_purchase_order_line set quantity_received = 1 where id = %s returning 1", a)
    with pytest.raises(psycopg.Error, match="cannot move"):
        sql(tenant, "update inventory_purchase_order set status = 'ordered' where id = %s returning 1", oid)


def test_a_supplier_is_added_and_named_for_products_from_the_app(world, client):
    tenant = world[0]
    pid = str(admin_rows("insert into inventory_variant (tenant_id, variant_gid, product_title, variant_title, sku, tracked) values (%s, 'gid://shopify/ProductVariant/1', 'Tee', '', 'TEE', true) returning id",
                         (tenant,))[0][0])
    saved = client("post", "/api/inventory/suppliers", json={"name": " Acme  Goods ", "lead_time_days": 9, "products": [pid], "moq": 12})
    assert saved.status_code == 200, saved.text
    assert saved.json() == {"name": "Acme Goods", "lead_time_days": 9, "products": 1}
    view = client("get", "/api/inventory/suppliers").json()
    assert view["suppliers"] == [{"name": "Acme Goods", "lead_time_days": 9}]
    assert [(p["id"], p["supplier"], p["moq"]) for p in view["products"]] == [(pid, "Acme Goods", 12)]
    assert client("post", "/api/inventory/suppliers", json={"name": "x", "lead_time_days": 1, "unit_cost_minor": 5}).status_code == 422
# figures with no product to hold them are refused rather than dropped
    bare = client("post", "/api/inventory/suppliers", json={"name": "Acme Goods", "lead_time_days": 9, "moq": 200})
    assert bare.status_code == 422 and "Choose the products" in bare.json()["detail"]
    # a name typed wrongly is removed again, and its products are left without a supplier
    assert client("post", "/api/inventory/suppliers", json={"name": "Flor Co", "lead_time_days": 3, "products": [pid]}).status_code == 200
    admin_rows("insert into inventory_purchase_order (tenant_id, supplier_id, supplier_name, lead_time_days, created_by) select tenant_id, id, name, 3, 'test' from inventory_supplier where tenant_id = %s and name = 'Flor Co' returning id", (tenant,))
    held = client("post", "/api/inventory/suppliers/remove", json={"name": "flor co"})
    assert held.status_code == 409 and "Finish or cancel it first" in held.json()["detail"]
    admin_rows("update inventory_purchase_order set status = 'cancelled' where tenant_id = %s and supplier_name = 'Flor Co' returning id", (tenant,))
    gone = client("post", "/api/inventory/suppliers/remove", json={"name": "flor co"})
    assert gone.status_code == 200 and gone.json() == {"name": "Flor Co", "products": 1}, gone.text
    view = client("get", "/api/inventory/suppliers").json()
    assert [s["name"] for s in view["suppliers"]] == ["Acme Goods"] and view["products"][0]["supplier"] is None
    assert client("post", "/api/inventory/suppliers/remove", json={"name": "Flor Co"}).status_code == 404
    # what "Change" takes away is taken away: an emptied minimum is forgotten, and an unticked product leaves the supplier
    named = {"name": "Acme Goods", "lead_time_days": 9, "products": [pid]}
    assert client("post", "/api/inventory/suppliers", json={**named, "moq": 40, "pack_size": 6}).status_code == 200
    assert client("post", "/api/inventory/suppliers", json={**named, "clear": ["moq"]}).status_code == 200
    held = client("get", "/api/inventory/suppliers").json()["products"][0]
    assert (held["supplier"], held["moq"], held["pack_size"]) == ("Acme Goods", 1, 6)
    # a form filled before someone raised the lead time does not put the older one back
    assert client("post", "/api/inventory/suppliers", json={**named, "lead_time_days": 45}).status_code == 200
    stale = client("post", "/api/inventory/suppliers", json={**named, "seen_lead_time_days": 9})
    assert stale.status_code == 409 and "to 45 days" in stale.json()["detail"], stale.text
    assert client("get", "/api/inventory/suppliers").json()["suppliers"] == [{"name": "Acme Goods", "lead_time_days": 45}]
    assert client("post", "/api/inventory/suppliers", json={**named, "lead_time_days": 12, "seen_lead_time_days": 45}).status_code == 200
    assert client("post", "/api/inventory/suppliers", json={**named, "products": [], "remove_products": [pid]}).status_code == 200
    assert client("get", "/api/inventory/suppliers").json()["products"][0]["supplier"] is None
    # a product moved to another supplier since the form was filled is not taken back
    assert client("post", "/api/inventory/suppliers", json={**named, "lead_time_days": 12}).status_code == 200
    assert client("post", "/api/inventory/suppliers", json={"name": "Rival Goods", "lead_time_days": 30, "products": [pid]}).status_code == 200
    seen = {**named, "lead_time_days": 12, "seen_lead_time_days": 12, "seen_products": [pid]}
    late = client("post", "/api/inventory/suppliers", json=seen)
    assert late.status_code == 409 and "Rival Goods" in late.json()["detail"], late.text
    assert client("get", "/api/inventory/suppliers").json()["products"][0]["supplier"] == "Rival Goods"
    # ticked without having been shown on this supplier: that is a move the person meant
    assert client("post", "/api/inventory/suppliers", json={**named, "lead_time_days": 12}).status_code == 200
    assert client("post", "/api/inventory/suppliers", json=seen).status_code == 200, "still where the form showed it"
    # unticked in the form while someone else moved it: it leaves nothing behind, and nothing is refused
    assert client("post", "/api/inventory/suppliers", json={"name": "Rival Goods", "lead_time_days": 30, "products": [pid]}).status_code == 200
    assert client("post", "/api/inventory/suppliers", json={**seen, "products": [], "remove_products": [pid]}).status_code == 200
    assert client("get", "/api/inventory/suppliers").json()["products"][0]["supplier"] == "Rival Goods"
    assert client("post", "/api/inventory/suppliers/remove", json={"name": "Rival Goods"}).status_code == 200
    refused = client("post", "/api/inventory/stock")
    assert refused.status_code == 409 and "No Shopify store" in refused.json()["detail"]


def test_a_disconnected_account_is_listed_while_its_figures_are_kept_and_they_can_still_be_deleted(world, client):
    tenant = world[0]
    cid = connect(tenant, "meta", "Gone account")
    admin_rows("insert into metric_snapshot (tenant_id, connection_id, metric_key, observed_on, value_numeric, currency, synced_at) values (%s, %s, 'ad_spend', current_date, 100, 'USD', now())",
               (tenant, cid))
    assert client("post", "/api/access/connections/%s/disconnect" % cid).json() == {"id": cid, "figures_kept": True}
    assert [d["id"] for d in client("get", "/api/access").json()["disconnected"]] == [cid]
    # without asking for the figures to go, there is nothing left to disconnect
    assert client("post", "/api/access/connections/%s/disconnect" % cid).status_code == 404
    assert client("post", "/api/access/connections/%s/disconnect?remove_figures=true" % cid).json() == {"id": cid, "figures_kept": False}
    assert client("get", "/api/access").json()["disconnected"] == []
    assert admin_rows("select count(*) from metric_snapshot where connection_id = %s", (cid,))[0][0] == 0
