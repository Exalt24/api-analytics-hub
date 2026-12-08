-- Two indexes for the read API, found by a load test (docs/load-testing.md, docs/test-runs/2026-12-09-load-test-*.txt).
--
-- Under load, pg_stat_statements ranked `select max(synced_at) from metric_snapshot` (run on every /api/kpis call, to say how stale the numbers are) and the sync log query
-- of /api/runs (`order by started_at desc limit 10`) first by total database time. Neither had an index that could answer it: idx_snapshot_read is (tenant_id, metric_key, observed_on)
-- and idx_run_recent is (tenant_id, connection_id, started_at), so for one tenant's rows (the row level security predicate is the leading column) Postgres read every
-- row of the tenant, to find one maximum and ten newest runs. With these two the planner walks each index from its end and stops after the first rows.
--
-- Plain CREATE INDEX, not CONCURRENTLY: the migration runner applies each file in one transaction, where CONCURRENTLY is refused, and both tables are append-mostly.
-- On a large live table build them by hand with CONCURRENTLY first; `if not exists` then makes this file a no-op.

create index if not exists idx_snapshot_tenant_synced on metric_snapshot (tenant_id, synced_at desc);
create index if not exists idx_run_tenant_started on sync_run (tenant_id, started_at desc);
