"""A list that shows the newest rows must not drop the ones a person still has to act on: receipts to check, parcels on the way, sale reports that failed."""
from __future__ import annotations

import asyncio
import os
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

psycopg = pytest.importorskip("psycopg", reason="psycopg not installed")
pytest.importorskip("fastapi")
pytest.importorskip("asyncpg")

DSN = os.environ.get("ANALYTICS_TEST_DSN", "postgresql://analytics:analytics@127.0.0.1:5433/analytics")


def _reachable() -> bool:
    try:
        with psycopg.connect(DSN, connect_timeout=3):
            return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _reachable(), reason="Postgres not reachable, run docker compose up -d")

from app.api.shopify_webhook import deliveries  # noqa: E402
from app.automations import receipts, shipping  # noqa: E402
from app.db import Database  # noqa: E402

TENANT = str(uuid.uuid4())


@pytest.fixture(scope="module")
def read():
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("drop schema if exists public cascade; create schema public")
        for name in ("001_init.sql", "002_control_plane.sql", "003_api_keys.sql", "004_observability.sql", "038_shopify_deliveries.sql", "070_conversion_retry.sql", "042_shipments.sql", "069_shipment_news.sql",
                     "043_receipts.sql", "055_shipment_follow.sql",
                     "057_receipt_details.sql", "084_receipt_file.sql"):
            conn.execute((ROOT / "migrations" / name).read_text(encoding="utf-8"))
        conn.execute("select set_config('app.tenant_id', %s, false)", (TENANT,))
        conn.execute("insert into tenant (id, slug, name) values (%s, 'older', 'older')", (TENANT,))
        conn.execute("insert into receipt (tenant_id, sha256, name, source, status, created_at) values (%s, 'old', 'old.pdf', 'upload', 'needs_review', now() - interval '90 days')",
                     (TENANT,))
        conn.execute("insert into receipt (tenant_id, sha256, name, source, status) select %s, 'n' || n, 'new-' || n || '.pdf', 'upload', 'confirmed' "
                     "from generate_series(1, 100) n", (TENANT,))
        conn.execute("insert into shipment (tenant_id, order_id, tracking_number, status, updated_at) values (%s, 'still-going', 'T0', 'tracking', now() - interval '90 days')",
                     (TENANT,))
        conn.execute("insert into shipment (tenant_id, order_id, tracking_number, status, delivered_at) select %s, 'o' || n, 'T' || n, 'delivered', now() "
                     "from generate_series(1, 100) n", (TENANT,))
        connection = conn.execute("insert into platform_connection (tenant_id, platform, external_account, credentials_enc) values (%s, 'shopify', 'older.myshopify.com', %s) "
                                  "returning id", (TENANT, b"x")).fetchone()[0]
        conn.execute("insert into shopify_delivery (connection_id, webhook_id, tenant_id, topic, order_id, conversion, received_at) values "
                     "(%s, 'lost', %s, 'orders/paid', 'lost-order', 'failed', now() - interval '3 days')", (connection, TENANT))
        conn.execute("insert into shopify_delivery (connection_id, webhook_id, tenant_id, topic, conversion) select %s, 'd' || n, %s, 'orders/paid', 'sent' "
                     "from generate_series(1, 50) n", (connection, TENANT))

    loop = asyncio.new_event_loop()
    db = Database(DSN, role="app_request")
    loop.run_until_complete(db.connect())
    yield lambda make: loop.run_until_complete(make(db))
    loop.run_until_complete(db.close())
    loop.close()


def test_a_receipt_still_to_be_checked_is_listed_past_the_newest_hundred(read):
    names = [r["name"] for r in read(lambda db: receipts.listed(db, TENANT))]
    assert len(names) == 101 and names[-1] == "old.pdf"


def test_a_parcel_not_yet_delivered_is_listed_past_the_newest_hundred(read):
    orders = [s["order_id"] for s in read(lambda db: shipping.listed(db, TENANT))]
    assert len(orders) == 101 and orders[-1] == "still-going"


def test_an_old_delivered_parcel_is_found_by_its_order_or_tracking_number(read):
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("select set_config('app.tenant_id', %s, false)", (TENANT,))
        conn.execute("insert into shipment (tenant_id, order_id, tracking_number, status, delivered_at, updated_at) "
                     "values (%s, '#900', 'ZZ900', 'delivered', now(), now() - interval '80 days')", (TENANT,))
    assert "#900" not in [s["order_id"] for s in read(lambda db: shipping.listed(db, TENANT))]
    assert read(lambda db: shipping.older(db, TENANT)) is True
    for words in ("#900", "zz900"):
        assert [s["order_id"] for s in read(lambda db: shipping.listed(db, TENANT, words))] == ["#900"]


def test_an_old_receipt_is_found_by_its_file_name_or_payee(read):
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("select set_config('app.tenant_id', %s, false)", (TENANT,))
        conn.execute("insert into receipt (tenant_id, sha256, name, details, source, status, created_at) "
                     "values (%s, 'paid', 'scan.pdf', '{\"vendor\": \"Harbour Freight Co\"}', 'upload', 'confirmed', now() - interval '80 days')", (TENANT,))
    assert "scan.pdf" not in [r["name"] for r in read(lambda db: receipts.listed(db, TENANT))]
    assert read(lambda db: receipts.older(db, TENANT)) is True
    for words in ("SCAN.pdf", "harbour"):
        assert [r["name"] for r in read(lambda db: receipts.listed(db, TENANT, words))] == ["scan.pdf"]


def test_a_sale_report_that_failed_is_listed_past_the_newest_fifty_messages(read):
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(db=None)))

    async def ask(db):
        request.app.state.db = db
        return await deliveries(request, SimpleNamespace(tenant_id=TENANT))

    found = read(ask)["deliveries"]
    assert len(found) == 51 and found[-1]["order_id"] == "lost-order"
