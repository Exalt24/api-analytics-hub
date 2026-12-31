"""Migration 030: the two indexes the load test found missing, and the proof the read queries use them.

A load test (docs/load-testing.md) ranked two statements first by database time: the freshness query of /api/kpis (`select max(synced_at) from metric_snapshot`) and the sync log
of /api/runs (`order by started_at desc limit 10`). Each read every row of the calling tenant. This file keeps that from coming back: the plan of each statement, run as the
request role with a tenant set (so the row level security predicate is in the plan, exactly as the API runs it), must be an index scan on the new index and must not read the
tenant's rows in bulk; and the control case drops the index and shows the plan really does change, so a green result means the index is what made it cheap.

The statements are the ones in app/api/main.py and app/db.py; a test below checks the text is still there.
"""
from __future__ import annotations

import os
import re
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

psycopg = pytest.importorskip("psycopg", reason="psycopg not installed")

DSN = os.environ.get("ANALYTICS_TEST_DSN", "postgresql://analytics:analytics@127.0.0.1:5433/analytics")

FRESHNESS = ("select case when bool_or(c.status <> 'revoked') then min(s.latest) filter (where c.status <> 'revoked') else max(s.latest) end "
             "from platform_connection c cross join lateral (select max(synced_at) as latest from metric_snapshot m where m.connection_id = c.id) s")
ONE_CONNECTION = "select max(synced_at) from metric_snapshot where connection_id = "
SYNC_LOG = ("select id, connection_id, trigger, status, started_at, finished_at, rows_written, api_calls, throttle_waits, error_detail "
            "from sync_run order by started_at desc limit 10")


def _reachable() -> bool:
    try:
        with psycopg.connect(DSN, connect_timeout=3):
            return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _reachable(), reason="Postgres not reachable, run docker compose up -d")

ROWS_PER_TENANT = 6000


@pytest.fixture(scope="module")
def world():
    """Two tenants with 6,000 snapshots and 6,000 runs each (a plan on a handful of rows proves nothing), the read path migrations, statistics gathered."""
    a, b = uuid.uuid4(), uuid.uuid4()
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("drop schema if exists public cascade")
        cur.execute("create schema public")
        for name in ("001_init.sql", "002_control_plane.sql", "003_api_keys.sql", "030_read_path_indexes.sql", "034_freshness_per_connection.sql"):
            cur.execute((ROOT / "migrations" / name).read_text(encoding="utf-8"))
        for tid, slug in ((a, "tenant-a"), (b, "tenant-b")):
            cur.execute("insert into tenant (id, slug, name) values (%s,%s,%s)", (tid, slug, slug))
            cur.execute("insert into platform_connection (tenant_id, platform, external_account, credentials_enc) values (%s,'shopify',%s,%s) returning id",
                        (tid, slug + ".invalid", b"placeholder"))
            cid = cur.fetchone()[0]
            cur.execute(
                """insert into metric_snapshot (tenant_id, connection_id, metric_key, observed_on, value_numeric, currency, synced_at)
                   select %s, %s, 'net_sales', current_date - i, 1000 + i, 'USD', now() - make_interval(mins => i) from generate_series(0, %s - 1) as g(i)""",
                (tid, cid, ROWS_PER_TENANT))
            cur.execute(
                """insert into sync_run (tenant_id, connection_id, trigger, window_start, window_end, status, started_at)
                   select %s, %s, 'schedule', current_date - 1, current_date, 'succeeded', now() - make_interval(mins => i) from generate_series(0, %s - 1) as g(i)""",
                (tid, cid, ROWS_PER_TENANT))
        cur.execute("analyze")
    return {"a": str(a), "b": str(b)}


def _plan(sql: str, tenant: str) -> str:
    """The plan the API would get: request role, transaction, app.tenant_id set, statement planned and run."""
    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        cur.execute('set local role "app_request"')
        cur.execute("select set_config('app.tenant_id', %s, true)", (tenant,))
        cur.execute("explain (analyze, buffers, costs off, timing off) " + sql)
        return "\n".join(r[0] for r in cur.fetchall())


def _shared_blocks(plan: str) -> int:
    """Buffers touched by the top of the plan, 'Buffers: shared hit=N read=M'."""
    m = re.search(r"Buffers: shared hit=(\d+)(?: read=(\d+))?", plan)
    return int(m.group(1)) + int(m.group(2) or 0)


def test_the_indexes_exist(world):
    names = {"idx_snapshot_tenant_synced", "idx_run_tenant_started", "idx_snapshot_connection_synced"}
    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        cur.execute("select indexname from pg_indexes where indexname = any(%s)", (list(names),))
        assert {r[0] for r in cur.fetchall()} == names


def _one_connection(tenant: str) -> str:
    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        cur.execute("select id from platform_connection where tenant_id = %s", (tenant,))
        return "%s'%s'::uuid" % (ONE_CONNECTION, cur.fetchone()[0])


def test_freshness_queries_use_the_connection_index_and_read_almost_nothing(world):
    for sql in (FRESHNESS, _one_connection(world["a"])):
        plan = _plan(sql, world["a"])
        assert "idx_snapshot_connection_synced" in plan, plan
        assert "Seq Scan on metric_snapshot" not in plan, plan
        assert _shared_blocks(plan) < 20, plan          # the tenant's 6,000 rows are about 50 heap blocks; one index walk is a handful


def test_sync_log_query_uses_its_index_and_reads_almost_nothing(world):
    plan = _plan(SYNC_LOG, world["a"])
    assert "idx_run_tenant_started" in plan, plan
    assert "Sort" not in plan and "Bitmap Heap Scan" not in plan, plan
    assert _shared_blocks(plan) < 20, plan


def test_control_without_the_indexes_the_same_queries_read_the_whole_tenant(world):
    """The same statements with the indexes dropped (in a transaction that is rolled back): the plans change and the block count rises, so the cases above fail for a reason."""
    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        cur.execute("drop index idx_snapshot_tenant_synced")
        cur.execute("drop index idx_snapshot_connection_synced")
        cur.execute("drop index idx_run_tenant_started")
        cur.execute('set local role "app_request"')
        cur.execute("select set_config('app.tenant_id', %s, true)", (world["a"],))
        out = {}
        for name, sql in (("freshness", FRESHNESS), ("sync_log", SYNC_LOG)):
            cur.execute("explain (analyze, buffers, costs off, timing off) " + sql)
            out[name] = "\n".join(r[0] for r in cur.fetchall())
        conn.rollback()
    assert "idx_snapshot_connection_synced" not in out["freshness"] and _shared_blocks(out["freshness"]) > 40, out["freshness"]
    assert "idx_run_tenant_started" not in out["sync_log"] and _shared_blocks(out["sync_log"]) > 40, out["sync_log"]


def test_answers_are_unchanged(world):
    """An index must not change the answer: the maximum is the newest synced_at of the caller's own rows, and the log is the ten newest runs, newest first."""
    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        cur.execute('set local role "app_request"')
        cur.execute("select set_config('app.tenant_id', %s, true)", (world["a"],))
        cur.execute(FRESHNESS)
        oldest_newest = cur.fetchone()[0]
        cur.execute("select min(latest) from (select max(synced_at) as latest from metric_snapshot group by connection_id) s")
        assert oldest_newest == cur.fetchone()[0]
        cur.execute(SYNC_LOG)
        rows = cur.fetchall()
        assert len(rows) == 10
        started = [r[4] for r in rows]
        assert started == sorted(started, reverse=True)
        cur.execute("select count(*) from sync_run")
        assert cur.fetchone()[0] == ROWS_PER_TENANT        # still only the caller's rows: row level security is untouched


def test_the_statements_here_are_the_ones_the_api_runs():
    main = (ROOT / "app" / "api" / "main.py").read_text(encoding="utf-8")
    db = (ROOT / "app" / "db.py").read_text(encoding="utf-8")
    assert '"%s"' % FRESHNESS in main
    assert '"%s$1::uuid"' % ONE_CONNECTION in main
    assert "order by started_at desc" in db and "limit $1" in db
