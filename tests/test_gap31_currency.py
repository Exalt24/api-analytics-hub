"""A company that sells in two currencies has money in both, often on the same day. The accounting and sales connectors keep one figure for each
currency and never add the two, so one sale in euros no longer stops every sync. Against the stand-in servers, over real HTTP."""
from __future__ import annotations

import os
import sys
import uuid
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_amazon_sp_api_connector as amazon_t  # noqa: E402
import test_harvest_connector as harvest_t  # noqa: E402
import test_odoo_connector as odoo_t  # noqa: E402
import test_quickbooks_connector as quickbooks_t  # noqa: E402
import test_salesforce_connector as salesforce_t  # noqa: E402
import test_xero_connector as xero_t  # noqa: E402
from vendor_helpers import collect, points_of, run  # noqa: E402

psycopg = pytest.importorskip("psycopg", reason="psycopg not installed")
pytest.importorskip("asyncpg")
from app.db import Database  # noqa: E402
from app.sync.runner import SyncRunner  # noqa: E402

START, END = date(2026, 10, 1), date(2026, 10, 4)


def money(pages, key):
    """{(day of month, currency): minor units} for one money figure, refusing two rows for the same day and currency."""
    found = {}
    for p in points_of(pages):
        if p.metric_key != key:
            continue
        assert (p.observed_on.day, p.currency) not in found
        found[(p.observed_on.day, p.currency)] = p.value_numeric
    return found


def both(first, other, *, home="USD", away="EUR"):
    """Days 1 to 3: `first` in the home currency and `other` in the other one on day 1, and a zero in each on the quiet days."""
    return {(1, home): first, (1, away): other, (2, home): 0, (2, away): 0, (3, home): 0, (3, away): 0}


def odoo():
    with odoo_t.FakeOdoo(api_key=odoo_t.KEY, database=odoo_t.DB) as server:
        server.add_order("2026-10-01 08:00:00", "10.00")
        server.add_order("2026-10-01 09:00:00", "7.00", currency="EUR")
        return run(collect(odoo_t.make(server), START, END))


def quickbooks():
    with quickbooks_t.FakeQuickBooks(token=quickbooks_t.TOKEN) as server:
        server.set_company(quickbooks_t.REALM, name="Two Currencies")
        server.add_invoice(quickbooks_t.REALM, "1", "2026-10-01", "10.00")
        server.add_invoice(quickbooks_t.REALM, "2", "2026-10-01", "7.00", currency="EUR")
        return run(collect(quickbooks_t.make(server, currency="USD"), START, END))


def xero():
    with xero_t.FakeXero(token=xero_t.TOKEN) as server:
        server.add_invoice("2026-10-01", "10.00", currency="USD")
        server.add_invoice("2026-10-01", "7.00", currency="EUR")
        return run(collect(xero_t.make(server), START, END))


def amazon():
    clock = amazon_t.Clock()
    with amazon_t.FakeSpApi(client_id=amazon_t.CLIENT_ID, client_secret=amazon_t.SECRET, refresh_token=amazon_t.REFRESH, now=clock) as server:
        server.add_order("1", "2026-10-01T08:00:00Z", total="10.00", currency="USD")
        server.add_order("2", "2026-10-01T09:00:00Z", total="7.00", currency="EUR")
        return run(collect(amazon_t.make(server, clock), START, END))


def salesforce():
    with salesforce_t.FakeSalesforce(client_id=salesforce_t.CLIENT_ID, client_secret=salesforce_t.SECRET, refresh_token=salesforce_t.REFRESH,
                                     multicurrency=True) as server:
        server.add_opportunity(1, salesforce_t.utc(1), close=date(2026, 10, 1), won=True, amount=Decimal("10.00"), currency="USD")
        server.add_opportunity(2, salesforce_t.utc(1), close=date(2026, 10, 1), won=True, amount=Decimal("7.00"), currency="EUR")
        return salesforce_t.fetch(server)


def harvest():
    with harvest_t.FakeHarvest(token=harvest_t.TOKEN, account_id=harvest_t.ACCOUNT) as server:
        server.add_project(1, "Dollars")
        server.add_project(2, "Euros", currency="EUR")
        server.add_entry(1, date(2026, 10, 1), "1.0", project=1, rate=10)
        server.add_entry(2, date(2026, 10, 1), "1.0", project=2, rate=7)
        return harvest_t.fetch(server)


@pytest.mark.parametrize("read, key, count", [
    (odoo, "odoo_order_amount", ("odoo_orders", 2)), (quickbooks, "invoiced_amount", ("invoices", 2)),
    (quickbooks, "invoice_open_balance", ("invoices", 2)), (xero, "invoiced_amount", ("invoices", 2)),
    (xero, "invoice_open_balance", ("invoices", 2)), (amazon, "amazon_order_revenue", ("amazon_orders", 2)),
    (salesforce, "sf_won_amount", ("sf_opportunities_won", 2)), (harvest, "harvest_billable_amount", ("harvest_time_entries", 2)),
])
def test_sales_in_two_currencies_on_one_day_are_both_kept_and_never_added(read, key, count):
    pages = read()
    assert money(pages, key) == both(1000, 700)
    counted = {p.observed_on.day: p.value_numeric for p in points_of(pages) if p.metric_key == count[0]}
    assert counted == {1: count[1], 2: 0, 3: 0}, "a count has no currency, so both sales are in the one count"


# ---------------------------------------------------------------- stored: one row for each currency of a day

ROOT = Path(__file__).resolve().parents[1]
DSN = os.environ.get("ANALYTICS_TEST_DSN", "postgresql://analytics:analytics@127.0.0.1:5433/analytics")


def _reachable() -> bool:
    try:
        with psycopg.connect(DSN, connect_timeout=3):
            return True
    except Exception:
        return False


needs_db = pytest.mark.skipif(not _reachable(), reason="Postgres not reachable, run docker compose up -d")


def sql(query, params=()):
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute(query, params)
        return cur.fetchall() if cur.description else None


@pytest.fixture(scope="module")
def stored_in():
    """A migrated database with one tenant and one Odoo connection; every migration twice is not needed, the newest one is."""
    tenant = uuid.uuid4()
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("drop schema if exists public cascade; create schema public")
        for path in sorted((ROOT / "migrations").glob("*.sql")):
            cur.execute(path.read_text(encoding="utf-8"))
        cur.execute(sorted((ROOT / "migrations").glob("*.sql"))[-1].read_text(encoding="utf-8"))
        cur.execute("grant usage on schema public to sync_worker")
        cur.execute("select set_config('app.tenant_id', %s, false)", (str(tenant),))
        cur.execute("insert into tenant (id, slug, name) values (%s, 'two', 'two')", (tenant,))
        cur.execute("insert into platform_connection (tenant_id, platform, external_account, display_name, credentials_enc) values (%s, 'odoo', 'x', 'Odoo', %s) returning id",
                    (tenant, b"ciphertext"))
        connection = cur.fetchone()[0]
    return {"tenant": tenant, "connection": connection}


def sync(stored_in, server):
    async def once():
        db = Database(DSN, max_size=2, role="sync_worker")
        await db.connect()
        connector = odoo_t.make(server)
        try:
            return await SyncRunner(db).run_once(tenant_id=str(stored_in["tenant"]), connection_id=str(stored_in["connection"]), connector=connector,
                                                 window_start=START, window_end=END, trigger="backfill")
        finally:
            await connector.aclose()
            await db.close()

    return run(once())


def amounts(stored_in):
    return {(day.day, currency): value for day, currency, value in sql(
        "select observed_on, currency, value_numeric from metric_snapshot where connection_id = %s and metric_key = 'odoo_order_amount'", (stored_in["connection"],))}


@needs_db
def test_the_sync_stores_both_currencies_and_drops_one_that_is_gone(stored_in):
    with odoo_t.FakeOdoo(api_key=odoo_t.KEY, database=odoo_t.DB) as server:
        server.add_order("2026-10-01 08:00:00", "10.00")
        euros = server.add_order("2026-10-01 09:00:00", "7.00", currency="EUR")
        first = sync(stored_in, server)
        assert first.status == "succeeded", (first.error_code, first.error_detail)
        assert amounts(stored_in) == both(1000, 700)
        again = sync(stored_in, server)
        assert again.status == "succeeded" and amounts(stored_in) == both(1000, 700)
        # the order in euros is cancelled: nothing is left in euros, so no euro row stays behind
        server.orders.remove(euros)
        assert sync(stored_in, server).status == "succeeded"
        assert amounts(stored_in) == {(1, "USD"): 1000, (2, "USD"): 0, (3, "USD"): 0}
        # and a company whose currency changes has its figures in the new one alone
        server.orders.clear()
        server.add_order("2026-10-01 08:00:00", "4.00", currency="GBP")
        assert sync(stored_in, server).status == "succeeded"
        assert amounts(stored_in) == {(1, "GBP"): 400, (2, "GBP"): 0, (3, "GBP"): 0}
    assert sql("select count(*) from metric_snapshot where connection_id = %s and metric_key = 'odoo_orders'", (stored_in["connection"],))[0][0] == 3
