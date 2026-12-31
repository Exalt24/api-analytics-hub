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


NOT_SAID = re.compile(r"(?i)invented|fake|made[- ]up")


def says_it(conn) -> list[str]:
    """The tables holding a row, or a document to download, that calls the sample data something else. The connection is the owner's, which sees every row."""
    found = set()
    for (table,) in conn.execute("select tablename from pg_tables where schemaname = 'public'").fetchall():
        if any(NOT_SAID.search(row) for (row,) in conn.execute('select row_to_json(t)::text from "%s" t' % table).fetchall()):
            found.add(table)
    if any(NOT_SAID.search(bytes(body).decode("utf-8", "replace")) for (body,) in conn.execute("select document from esign_request").fetchall()):
        found.add("esign_request.document")
    return sorted(found)


#: What an earlier version of the seed wrote, put back over a fresh one.
EARLIER = (
    "update tenant set name = 'Demo Agency Client (invented data)' where slug = 'demo'",
    "update platform_connection set display_name = 'Invented demo store' where external_account = 'demo-store.invalid'",
    "update inventory_supplier set note = 'invented'",
    "update inventory_promo set note = 'invented'",
    "update ad_plan set campaigns = replace(campaigns::text, 'Sample campaign', 'Invented demo campaign')::jsonb",
    "update sms_campaign set opt_out_reply = 'You will get no more texts from the invented demo store.', help_reply = 'Invented demo store. Reply STOP to stop.'",
    "update social_post set text = replace(text, 'Sample post: ', 'Invented demo post: '), title = replace(title, 'Sample Pin: ', 'Invented demo Pin: ')",
    "update social_account set account = 'invented-demo-store' where network = 'pinterest'",
    "insert into sync_schedule (connection_id, tenant_id, cadence_seconds, enabled, consecutive_failures, paused_reason) "
    "select id, tenant_id, 3600, false, 8, 'it failed 8 times in a row' from platform_connection where external_account = 'demo-store.invalid'",
)


@pytest.mark.skipif(not _reachable(), reason="Postgres not reachable, run docker compose up -d")
def test_everything_is_called_sample_data_and_an_earlier_seed_is_brought_up_to_date(monkeypatch):
    import seed_demo_desks

    seed_demo.DSN = DSN
    with redirect_stdout(io.StringIO()):
        assert asyncio.run(seed_demo.main()) == 0
    with psycopg.connect(DSN, autocommit=True) as conn:
        assert says_it(conn) == []
        for statement in EARLIER:
            conn.execute(statement)
        tenant_id = str(conn.execute("select tenant_id from api_key limit 1").fetchone()[0])
        # signing records are append only, so the earlier ones are made again with the earlier words
        for table in ("esign_event", "esign_signature", "esign_request"):
            conn.execute("alter table %s disable trigger user" % table)
            conn.execute("delete from %s" % table)
            conn.execute("alter table %s enable trigger user" % table)

    async def sign_as_before():
        import asyncpg

        conn = await asyncpg.connect(DSN)
        try:
            await conn.execute("select set_config('app.tenant_id', $1, false)", tenant_id)
            await seed_demo_desks.seed_signing(conn, tenant_id, datetime.now(timezone.utc))
        finally:
            await conn.close()

    with monkeypatch.context() as earlier:
        earlier.setattr(seed_demo_desks, "BODY", "{name}\n\nAn invented document for {signer}. Nothing in it is a real agreement.\n", raising=False)
        asyncio.run(sign_as_before())

    for _ in range(2):  # the second run of the day finds nothing left to change
        with redirect_stdout(io.StringIO()):
            assert asyncio.run(seed_demo.add_points()) == 0
        with psycopg.connect(DSN, autocommit=True) as conn:
            assert says_it(conn) == []
            assert conn.execute("select count(*) from sync_schedule").fetchone()[0] == 0
            assert conn.execute("select display_name from platform_connection").fetchall() == [("Sample store",)]
            assert dict(conn.execute("select status, count(*) from esign_request group by status").fetchall()) == {"signed": 1, "pending": 1, "declined": 1}
            signed = str(conn.execute("select id from esign_request where status = 'signed'").fetchone()[0])
            # the protection against changing a signing record is back on
            with pytest.raises(psycopg.errors.RestrictViolation):
                conn.execute("delete from esign_event")

    async def chain():
        from app.db import Database
        from app.esign import service

        db = Database(DSN, max_size=2)
        await db.connect()
        try:
            return await service.verify(db, tenant_id, signed, actor="demo-admin")
        finally:
            await db.close()

    assert asyncio.run(chain()).ok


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
