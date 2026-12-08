#!/usr/bin/env python
# LIFESPAN: permanent (read-only helper for the load test in loadtest/)
"""EXPLAIN (ANALYZE, BUFFERS) the three queries the read API runs per request, the way the API runs them: as the app_request role, inside a transaction, with app.tenant_id set to
one seeded tenant (the first in loadtest/keys.json), so the row level security predicate is part of the plan. Each statement is run twice and the second plan is printed (warm cache).

    python loadtest/explain.py [--tenant-index 0]

The statements are copied from app/db.py (fetch_kpis, latest_runs) and app/api/main.py (the freshness query in /api/kpis). If one of those changes, change it here too;
tests/test_load_indexes.py checks that the freshness and sync log statements here still appear in those files.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path

import asyncpg

DSN = os.environ.get("ANALYTICS_TEST_DSN", "postgresql://analytics:analytics@127.0.0.1:5433/analytics")
KEYS = Path(__file__).resolve().parent / "keys.json"

QUERIES = {
    "freshness (/api/kpis, every call)": ("select max(synced_at) from metric_snapshot", []),
    "sync log (/api/runs)": (
        "select id, connection_id, trigger, status, started_at, finished_at, rows_written, api_calls, throttle_waits, error_detail from sync_run order by started_at desc limit $1", [10]),
    "kpi window, 90 days (/api/kpis)": (
        "select observed_on, metric_key, value_numeric, currency from metric_snapshot where observed_on > current_date - $1::int and ($2::uuid is null or connection_id = $2::uuid) "
        "order by observed_on, metric_key", [90, None]),
}


async def plan(conn: asyncpg.Connection, sql: str, params: list) -> list[str]:
    # asyncpg cannot EXPLAIN a parameterised statement with typed placeholders directly in all cases, so the parameters are inlined as literals for the plan only
    text = sql
    for i, p in reversed(list(enumerate(params, 1))):
        text = text.replace("$%d::int" % i, "%d::int" % p if p is not None else "null::int").replace("$%d::uuid" % i, "null::uuid" if p is None else "'%s'::uuid" % p)
        text = text.replace("$%d" % i, str(p))
    rows = await conn.fetch("explain (analyze, buffers, settings) " + text)
    return [r[0] for r in rows]


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tenant-index", type=int, default=0)
    args = ap.parse_args()
    tenant = json.loads(KEYS.read_text())[args.tenant_index]["tenant_id"]
    conn = await asyncpg.connect(DSN)
    try:
        print("postgres:", await conn.fetchval("show server_version"), "| tenant:", "index %d of keys.json" % args.tenant_index)
        for label, (sql, params) in QUERIES.items():
            for attempt in (1, 2):
                async with conn.transaction():
                    await conn.execute('set local role "app_request"')
                    await conn.execute("select set_config('app.tenant_id', $1, true)", tenant)
                    lines = await plan(conn, sql, params)
            print("\n== %s\n%s" % (label, "\n".join(lines)))
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(main())
