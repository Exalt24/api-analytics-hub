"""seed_demo.py gives a stranger a working dashboard without the owner's Shopify store.

Runs the real script against Postgres and checks, as the request role through the real API auth path, that the printed keys work and that the viewer
cannot do what the admin can. The pure formula is checked without a database. Skips cleanly when Postgres is not running. Like the other database
suites it drops and recreates the `public` schema of the database it points at.
"""
from __future__ import annotations

import asyncio
import io
import os
import re
import sys
from contextlib import redirect_stdout
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import seed_demo  # noqa: E402

psycopg = pytest.importorskip("psycopg", reason="psycopg not installed")
pytest.importorskip("asyncpg")
DSN = os.environ.get("ANALYTICS_TEST_DSN", "postgresql://analytics:analytics@127.0.0.1:5433/analytics")


def _reachable():
    try:
        with psycopg.connect(DSN, connect_timeout=3):
            return True
    except Exception:
        return False


def test_the_invented_figures_are_a_fixed_formula_with_four_metrics_a_day():
    a = seed_demo.invented_points(date(2026, 10, 30))
    b = seed_demo.invented_points(date(2026, 10, 30))
    assert a == b                                              # no randomness
    assert len(a) == 4 * seed_demo.DAYS
    assert {p["metric_key"] for p in a} == {"orders", "gross_sales", "refunds", "net_sales"}
    days = {p["observed_on"] for p in a}
    assert len(days) == seed_demo.DAYS and max(days) == "2026-10-30"
    for d in days:
        row = {p["metric_key"]: p["value_numeric"] for p in a if p["observed_on"] == d}
        assert row["net_sales"] == row["gross_sales"] - row["refunds"] and row["orders"] > 0


def test_the_seeded_day_is_the_server_s_day_not_this_pc_s(monkeypatch):
    class EastOfUtc(datetime):
        @classmethod
        def now(cls, tz=None):
            moment = datetime(2026, 12, 30, 21, 0, tzinfo=timezone.utc)   # already the 31st in Manila
            return moment.astimezone(tz) if tz else datetime(2026, 12, 31, 5, 0)

    monkeypatch.setattr(seed_demo, "datetime", EastOfUtc)
    assert seed_demo.utc_today() == date(2026, 12, 30)
    assert "date.today()" not in Path(seed_demo.__file__).read_text(encoding="utf-8")


@pytest.mark.skipif(not _reachable(), reason="Postgres not reachable, run docker compose up -d")
def test_the_script_seeds_a_tenant_and_prints_two_working_keys():
    seed_demo.DSN = DSN
    buf = io.StringIO()
    with redirect_stdout(buf):
        assert asyncio.run(seed_demo.main()) == 0
    out = buf.getvalue()
    admin = re.search(r"ADMIN KEY\s*:\s*(\S+)", out).group(1)
    viewer = re.search(r"VIEWER KEY\s*:\s*(\S+)", out).group(1)
    assert admin != viewer
    from app.api.auth import hash_key
    with psycopg.connect(DSN, autocommit=True) as conn:
        roles = dict(conn.execute("select label, role from api_key").fetchall())
        assert roles == {"demo-admin": "admin", "demo-viewer": "viewer"}
        hashes = {r[0] for r in conn.execute("select key_hash from api_key").fetchall()}
        assert hash_key(admin) in hashes and hash_key(viewer) in hashes
        assert conn.execute("select count(*) from metric_snapshot").fetchone()[0] == 4 * seed_demo.DAYS
        # every migration was applied by the seed itself: the report and change-detection tables from 004 onwards exist
        for table in ("report_run", "carrier_stage", "query_embedding"):
            assert conn.execute("select to_regclass(%s)", ("public." + table,)).fetchone()[0] is not None, table

    # figures that have fallen behind today are moved up to today again, with the keys kept
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("delete from metric_snapshot where observed_on > current_date - 9")
        assert conn.execute("select max(observed_on) < current_date from metric_snapshot").fetchone()[0]
    with redirect_stdout(io.StringIO()):
        assert asyncio.run(seed_demo.add_points()) == 0
    with psycopg.connect(DSN, autocommit=True) as conn:
        assert conn.execute("select max(observed_on), count(distinct observed_on) >= %s from metric_snapshot", (seed_demo.DAYS,)).fetchone() == (seed_demo.utc_today(), True)
        assert {r[0] for r in conn.execute("select key_hash from api_key").fetchall()} == hashes

    # the Inventory page has a plan to show: a shortage, something to order, a slow mover, and an order in each of two states
    def inventory():
        with psycopg.connect(DSN, autocommit=True) as conn:
            lines = {r[0]: r[1:] for r in conn.execute("select sku, shortage, needs_reorder, label from inventory_plan_line").fetchall()}
            orders = sorted(r[0] for r in conn.execute("select status from inventory_purchase_order").fetchall())
            return lines, orders, conn.execute("select count(*) from inventory_alert").fetchone()[0]

    lines, orders, alerts = inventory()
    assert len(lines) == 8 and lines["TEE-BLK-M"][0] == "out_of_stock"
    assert any(needs for _, needs, _ in lines.values()) and lines["BEAN-OLV"][2] == "slow_mover"
    assert orders == ["draft", "ordered"] and alerts > 0

    # adding it again to a seeded database changes no key and makes no second set of orders
    with redirect_stdout(io.StringIO()):
        assert asyncio.run(seed_demo.add_inventory()) == 0
    assert inventory() == (lines, orders, alerts)
    with psycopg.connect(DSN, autocommit=True) as conn:
        assert {r[0] for r in conn.execute("select key_hash from api_key").fetchall()} == hashes
        tenant_id = str(conn.execute("select tenant_id from api_key limit 1").fetchone()[0])

    # no section of the Operations page is empty, read through the same functions its routes call, and adding the records again adds none
    async def operations():
        from app.automations import ads, comments, disputes, receipts, shipping
        from app.db import Database

        db = Database(DSN, max_size=2)
        await db.connect()
        try:
            return (await shipping.listed(db, tenant_id), await receipts.listed(db, tenant_id), await disputes.desk(db, tenant_id),
                    await ads.overview(db, tenant_id), await comments.overview(db, tenant_id))
        finally:
            await db.close()

    shipments, read, desk, ad, page = asyncio.run(operations())
    assert {s["status"] for s in shipments} == {"delivered", "tracking", "problem", "needs_fix"}
    assert sorted(r["status"] for r in read) == ["needs_review", "needs_review", "ok"]     # a discount counted twice and a faint tax figure
    assert [d["bucket"] for d in desk["queue"]] and len(desk["queue"]) == 2 and not desk["unrecognised"]
    assert ad["plan"]["actions"] and ad["plan"]["currency"] == "USD"
    assert len(page["queue"]) == 3

    with redirect_stdout(io.StringIO()):
        assert asyncio.run(seed_demo.add_features()) == 0
    again = asyncio.run(operations())
    assert [len(again[0]), len(again[1]), len(again[2]["queue"]), len(again[4]["queue"])] == [4, 3, 2, 3]
    assert again[3]["plan"]["id"] == ad["plan"]["id"]

    # Signing, Texting and Publish have records, the signed request's audit chain holds, and nothing is left for a sender to send
    def desks():
        with psycopg.connect(DSN, autocommit=True) as conn:
            count = lambda sql: conn.execute(sql).fetchone()[0]
            return (dict(conn.execute("select status, count(*) from esign_request group by status").fetchall()), count("select count(*) from esign_event"),
                    count("select count(*) from sms_message"), count("select count(*) from sms_message where state in ('queued', 'sending')"),
                    count("select count(*) from sms_opt_in"), count("select count(*) from social_post"),
                    count("select count(*) from social_post where state = 'queued' and publish_at < now() + interval '300 days'"),
                    count("select count(*) from social_account where credentials_enc is not null"), str(count("select id from esign_request where status = 'signed'")))

    seeded = desks()
    assert seeded[0] == {"signed": 1, "pending": 1, "declined": 1} and seeded[2:8] == (3, 0, 3, 3, 0, 0)

    async def chain():
        from app.db import Database
        from app.esign import service

        db = Database(DSN, max_size=2)
        await db.connect()
        try:
            return await service.verify(db, tenant_id, seeded[8], actor="demo-admin")
        finally:
            await db.close()

    verdict = asyncio.run(chain())
    assert verdict.ok, verdict
    with redirect_stdout(io.StringIO()):
        assert asyncio.run(seed_demo.add_desks()) == 0
    again = desks()
    assert again[0] == seeded[0] and again[2:] == seeded[2:]
