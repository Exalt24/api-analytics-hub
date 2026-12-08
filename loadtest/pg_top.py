#!/usr/bin/env python
# LIFESPAN: permanent (read-only helper for the load test in loadtest/)
"""Print the statements pg_stat_statements saw, ranked by total execution time, with calls, mean time and buffers touched per call.

    python loadtest/pg_top.py --reset      zero the counters (run before a load run)
    python loadtest/pg_top.py [--limit 8]  rank what ran since the reset

Reads only the statistics view. Needs the server started with loadtest/compose.loadtest.yaml and the extension created by seed_load.py.
"""
from __future__ import annotations

import argparse
import asyncio
import os

import asyncpg

DSN = os.environ.get("ANALYTICS_TEST_DSN", "postgresql://analytics:analytics@127.0.0.1:5433/analytics")


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--reset", action="store_true")
    ap.add_argument("--limit", type=int, default=8)
    args = ap.parse_args()
    conn = await asyncpg.connect(DSN)
    try:
        if args.reset:
            await conn.execute("select pg_stat_statements_reset()")
            print("pg_stat_statements reset")
            return
        rows = await conn.fetch(
            """
            select calls, round(total_exec_time::numeric, 0) as total_ms, round(mean_exec_time::numeric, 3) as mean_ms,
                   round(((shared_blks_hit + shared_blks_read)::numeric / greatest(calls, 1)), 1) as blocks_per_call,
                   rows / greatest(calls, 1) as rows_per_call, left(regexp_replace(query, '\\s+', ' ', 'g'), 150) as query
              from pg_stat_statements
             where query not ilike '%pg_stat_statements%'
             order by total_exec_time desc limit $1
            """, args.limit)
        total = await conn.fetchval("select round(sum(total_exec_time)::numeric, 0) from pg_stat_statements where query not ilike '%pg_stat_statements%'")
        print("total database execution time of every statement since the reset: %s ms" % total)
        print("%8s %10s %9s %10s %9s  %s" % ("calls", "total_ms", "mean_ms", "blks/call", "rows/call", "query"))
        for r in rows:
            print("%8d %10s %9s %10s %9d  %s" % (r["calls"], r["total_ms"], r["mean_ms"], r["blocks_per_call"], r["rows_per_call"], r["query"]))
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(main())
