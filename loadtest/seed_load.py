#!/usr/bin/env python
# LIFESPAN: permanent (the data set the load test in loadtest/ runs against)
"""Fill the local Postgres with a large, INVENTED multi-tenant data set and write the viewer keys the load test uses.

seed_demo.py writes 480 rows for one tenant, which no query plan can tell from another. This writes the same tables through plain SQL at a size where the plan matters:
by default 10 tenants, 5 connections each (shopify, ga4, meta_ads, google_ads, search_console), 23 metric series per tenant and 730 days of daily snapshots, which is
167,900 metric_snapshot rows (16,790 per tenant), plus 2 sync runs a day for every connection (73,000 sync_run rows, 7,300 per tenant). Deliberately small: the data and the Postgres
container (capped at 1 GB, loadtest/compose.loadtest.yaml) must fit in memory with room to spare on a desktop that is doing other work. Every figure is a fixed formula of the day and the series (no randomness), so two runs
write the same data. Like seed_demo.py it DROPS AND RECREATES the `public` schema of the database it points at (the local docker Postgres on 5433 by default) and applies every migration first.

    python loadtest/seed_load.py                    # defaults above
    python loadtest/seed_load.py --tenants 20 --days 365

It prints the row counts it read back from the database and writes `loadtest/keys.json` (git-ignored): one viewer API key per tenant, invented, valid only against this local database.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import asyncpg

from app.api.auth import generate_key, hash_key

DSN = os.environ.get("ANALYTICS_TEST_DSN", "postgresql://analytics:analytics@127.0.0.1:5433/analytics")

#: platform -> its metric series. Money series carry a currency, as the table's check demands.
PLATFORMS = {
    "shopify": [("orders", None), ("gross_sales", "USD"), ("refunds", "USD"), ("net_sales", "USD"), ("avg_order_value", "USD"), ("customers", None)],
    "ga4": [("sessions", None), ("page_views", None), ("key_events", None), ("users", None)],
    "meta_ads": [("ad_spend", "USD"), ("ad_clicks", None), ("ad_impressions", None), ("ad_purchases", None), ("ad_purchase_value", "USD")],
    "google_ads": [("ad_spend", "USD"), ("ad_clicks", None), ("ad_impressions", None), ("ad_purchases", None), ("ad_purchase_value", "USD")],
    "search_console": [("search_clicks", None), ("search_impressions", None), ("search_position", None)],
}
RUNS_PER_DAY = 2


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tenants", type=int, default=10)
    ap.add_argument("--days", type=int, default=730)
    ap.add_argument("--keys-out", default=str(ROOT / "loadtest" / "keys.json"))
    args = ap.parse_args()

    started = time.perf_counter()
    conn = await asyncpg.connect(DSN)
    try:
        await conn.execute("drop schema if exists public cascade; create schema public")
        has_vector = await conn.fetchval("select count(*) from pg_available_extensions where name = 'vector'")
        for path in sorted((ROOT / "migrations").glob("*.sql")):
            if path.name.startswith("010_") and not has_vector:
                continue
            await conn.execute(path.read_text(encoding="utf-8"))

        tenant_ids = [uuid.uuid4() for _ in range(args.tenants)]
        await conn.executemany("insert into tenant (id, slug, name) values ($1,$2,$3)",
                               [(t, "load-%03d" % i, "Invented load tenant %03d" % i) for i, t in enumerate(tenant_ids)])

        # one connection per platform per tenant; the credential column is a placeholder blob that is never decrypted, because the read path never selects it
        connections = []
        for t in tenant_ids:
            for platform in PLATFORMS:
                connections.append((uuid.uuid4(), t, platform, "%s-%s.invalid" % (platform, str(t)[:8]), b"\x01placeholder-never-decrypted"))
        await conn.executemany(
            "insert into platform_connection (id, tenant_id, platform, external_account, display_name, credentials_enc) values ($1,$2,$3,$4,$4,$5)", connections)

        # the series table: (connection, metric, currency, series number), then every day of every series by generate_series
        series = []
        for cid, t, platform, _, _ in connections:
            for n, (metric, cur) in enumerate(PLATFORMS[platform]):
                series.append((cid, t, metric, cur, n))
        await conn.execute("create temp table load_series (connection_id uuid, tenant_id uuid, metric_key text, currency char(3), n int)")
        await conn.copy_records_to_table("load_series", records=series)

        await conn.execute(
            """
            insert into metric_snapshot (tenant_id, connection_id, metric_key, observed_on, value_numeric, currency, raw, synced_at)
            select s.tenant_id, s.connection_id, s.metric_key, current_date - d.i,
                   ((1000 + s.n * 377 + (d.i * 31 + s.n * 7) % 997) * (1 + (d.i % 7)) * (case when s.currency is null then 1 else 100 end))::bigint,
                   s.currency, jsonb_build_object('source', 'invented', 'series', s.n),
                   (current_date - d.i)::timestamptz + interval '23 hours' + (s.n * interval '1 minute')
              from load_series s cross join generate_series(0, $1::int - 1) as d(i)
            """, args.days)

        await conn.execute(
            """
            insert into sync_run (tenant_id, connection_id, trigger, window_start, window_end, status, rows_written, api_calls, started_at, finished_at)
            select c.tenant_id, c.id, 'schedule', current_date - d.i - 1, current_date - d.i, 'succeeded', 5 + (d.i % 5), 2,
                   (current_date - d.i)::timestamptz + (r.h * interval '6 hours'), (current_date - d.i)::timestamptz + (r.h * interval '6 hours') + interval '12 seconds'
              from platform_connection c cross join generate_series(0, $1::int - 1) as d(i) cross join generate_series(0, $2::int - 1) as r(h)
            """, args.days, RUNS_PER_DAY)

        keys = []
        rows = []
        for t in tenant_ids:
            raw = generate_key()
            keys.append({"tenant_id": str(t), "viewer_key": raw})
            rows.append((t, hash_key(raw), "load-viewer", "viewer"))
        await conn.executemany("insert into api_key (tenant_id, key_hash, label, role) values ($1,$2,$3,$4)", rows)
        Path(args.keys_out).write_text(json.dumps(keys, indent=1), encoding="utf-8")

        await conn.execute("analyze")
        # the extension lives in `public`, which this script just recreated; it only works when the server preloaded it (loadtest/compose.loadtest.yaml)
        if "pg_stat_statements" in (await conn.fetchval("show shared_preload_libraries")):
            await conn.execute("create extension if not exists pg_stat_statements")
        counts = {}
        for table in ("tenant", "platform_connection", "metric_snapshot", "sync_run", "api_key"):
            counts[table] = await conn.fetchval("select count(*) from %s" % table)
        size = await conn.fetchval("select pg_size_pretty(pg_database_size(current_database()))")
        snap = await conn.fetchval("select pg_size_pretty(pg_total_relation_size('metric_snapshot'))")
        print("seeded in %.1f s" % (time.perf_counter() - started))
        for k, v in counts.items():
            print("rows %-20s %d" % (k, v))
        print("metric_snapshot total size (table and indexes):", snap)
        print("database size:", size)
        print("keys written to", args.keys_out)
        return 0
    finally:
        await conn.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
