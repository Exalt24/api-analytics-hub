#!/usr/bin/env python
# LIFESPAN: permanent (read-only helper for the load test in loadtest/)
"""Print the facts about the database a load run needs on record: server version, the memory settings that matter, row counts and the indexes on the two big tables."""
from __future__ import annotations

import asyncio
import os

import asyncpg

DSN = os.environ.get("ANALYTICS_TEST_DSN", "postgresql://analytics:analytics@127.0.0.1:5433/analytics")


async def main() -> None:
    c = await asyncpg.connect(DSN)
    try:
        print("postgres  : %s | shared_buffers %s | work_mem %s | max_connections %s" % (
            await c.fetchval("show server_version"), await c.fetchval("show shared_buffers"), await c.fetchval("show work_mem"), await c.fetchval("show max_connections")))
        for t in ("metric_snapshot", "sync_run", "platform_connection", "tenant", "api_key"):
            print("rows      : %-20s %d" % (t, await c.fetchval("select count(*) from " + t)))
        for t in ("metric_snapshot", "sync_run"):
            print("size      : %-20s %s (table and indexes)" % (t, await c.fetchval("select pg_size_pretty(pg_total_relation_size($1::regclass))", t)))
        for r in await c.fetch("select tablename, indexname from pg_indexes where tablename in ('metric_snapshot', 'sync_run') order by tablename, indexname"):
            print("index     : %s.%s" % (r["tablename"], r["indexname"]))
    finally:
        await c.close()


if __name__ == "__main__":
    asyncio.run(main())
