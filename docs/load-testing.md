# Load testing the read API

*One load test, one bottleneck found with the database's own statistics, one fix (migration 030, two indexes), the same load run again. Every figure below is copied from a file in [docs/test-runs](test-runs/); the raw runs are also in `loadtest/results/`.*

## What was run

The read paths the dashboard uses, against the real FastAPI app (one uvicorn process, as `railway.json` starts it) and a real Postgres 17.12 in Docker, with k6 v2.4.0 as the load generator ([loadtest/read_mix.js](../loadtest/read_mix.js)). The mix is `/api/kpis?days=7` 30%, `days=30` 30%, `days=90` 20%, `/api/runs` 10%, `/api/connections` 10%, with one viewer key per tenant picked at random per request, so row level security is exercised across tenants. No think time: each client sends its next request as soon as the last one answers.

Data: [loadtest/seed_load.py](../loadtest/seed_load.py) writes invented data through plain SQL, 10 tenants, 5 connections each, 23 metric series per tenant and 730 days of daily snapshots: 167,900 `metric_snapshot` rows (16,790 per tenant) and 73,000 `sync_run` rows. The Postgres container was capped at 1 GB with `shared_buffers=64MB` ([loadtest/compose.loadtest.yaml](../loadtest/compose.loadtest.yaml)); everything else is the image default.

Machine, read from it by the run itself ([before-series](test-runs/2026-12-09-load-test-before-series.txt)): AMD Ryzen 7 9800X3D (8 cores, 16 threads), 61.6 GB RAM, Windows 11 Pro build 26300, Docker 29.10.1 with 6 CPUs for its VM, Python 3.13.14, uvicorn 0.54.0, FastAPI 0.162.0, asyncpg 0.32.0.

Each level (1, 10 and 50 concurrent clients) ran for 30 seconds, three times, after a 10 second warm-up that is not counted.

## The bottleneck, and how it was proved

At 10 clients the 30 second run spent 22,508 ms of database execution time. `pg_stat_statements` ranked one statement first: `select max(synced_at) from metric_snapshot`, run on every `/api/kpis` call to say how stale the numbers are. It took 14,357 ms of that (64%), at 1,228.9 buffers per call, for one row returned. Second by cost per call was the sync log of `/api/runs` (`order by started_at desc limit 10`, 1,496.1 buffers per call for ten rows).

`EXPLAIN (ANALYZE, BUFFERS)` run as the request role with a tenant set, so the row level security predicate is in the plan ([before](test-runs/2026-12-09-load-test-before-explain.txt)), shows why: the freshness query reads all of the tenant's rows (1,133 buffers, 2.250 ms) to find one maximum, and the sync log reads all of the tenant's runs and sorts them to keep ten (1,497 buffers, 2.050 ms). `idx_snapshot_read` is `(tenant_id, metric_key, observed_on)` and `idx_run_recent` is `(tenant_id, connection_id, started_at)`, so neither can answer a maximum or a newest-first limit.

## The fix

[migrations/030_read_path_indexes.sql](../migrations/030_read_path_indexes.sql): `idx_snapshot_tenant_synced` on `metric_snapshot (tenant_id, synced_at desc)` and `idx_run_tenant_started` on `sync_run (tenant_id, started_at desc)`. Applied to the same database, same rows, in 0.08 s ([output](test-runs/2026-12-09-load-test-apply-migration.txt)); the indexes are 2,920 kB and 1,104 kB. No application code changed.

## Before and after, the same load

Median of three 30 second runs per level, with each run's requests per second in brackets ([summary](test-runs/2026-12-09-load-test-before-after-summary.txt)). No request failed in any run.

| Clients | Series | Requests per second | p50 ms | p95 ms | p99 ms |
|---|---|---|---|---|---|
| 1 | before | 76.3 [86.5, 76.3, 74.3] | 11.5 | 19.2 | 25.7 |
| 1 | after | 104.9 [104.6, 104.9, 111.9] | 8.8 | 13.7 | 16.1 |
| 10 | before | 245.6 [245.6, 199.8, 254.4] | 35.5 | 74.0 | 135.8 |
| 10 | after | 288.7 [261.9, 288.7, 308.9] | 30.6 | 58.3 | 114.9 |
| 50 | before | 244.3 [251.6, 199.3, 244.3] | 183.5 | 355.7 | 508.3 |
| 50 | after | 276.1 [261.8, 276.1, 299.0] | 162.2 | 317.5 | 437.7 |

The database side of the same runs:

| | Before | After |
|---|---|---|
| Freshness query, plan | 1,133 buffers, 2.250 ms | 4 buffers, 0.018 ms |
| Sync log query, plan | 1,497 buffers, 2.050 ms | 5 buffers, 0.030 ms |
| Database execution time over a 10 client run, all statements | 22,508 ms | 5,376 ms |
| Database execution time over a 50 client run, all statements | 21,560 ms | 5,155 ms |
| Postgres container CPU seconds over a 31 s window, 10 clients (median) | 28.3 | 11.9 |

So the fix cut the database work by about three quarters and raised throughput by 13 to 37 percent, with the p99 down by 14 to 37 percent. The gain at 10 and 50 clients is smaller than the database saving because the next limit is the application: the single uvicorn process used 26.2 to 29.2 CPU seconds in each 31 second window at 10 and 50 clients, before and after, which is one core nearly saturated. That is the ceiling the numbers show, around 250 to 300 requests per second for this mix; the next step would be more than one worker, which was not run.

## What this does not show

- One machine and loopback. The load generator, the API, Postgres and everything else on the desktop share one CPU; k6 used 2.3 to 3.7 CPU seconds per window at 10 and 50 clients. Run to run the same load varied by up to about 27 percent (10 clients before: 199.8 against 254.4) (the bracketed figures), which is why three runs and a median are shown.
- Invented data, small: 10 tenants and 167,900 snapshot rows, all of it in memory. A cold cache or a table of hundreds of millions of rows would shift the numbers; the plan change (an index walk of a handful of buffers in place of reading the tenant's rows) would hold, and its saving would grow with a tenant's history.
- Reads only. The two indexes are extra work for every insert into `metric_snapshot` and `sync_run`; that cost was not measured.
- The 90 day window query of `/api/kpis` was not changed (1.056 ms and 280 buffers after, against 1.029 ms and 280 before): it returns about 2,070 rows per call and uses the existing index. It is the next candidate in the database, behind the application's own CPU.
- A first, larger seed (100 tenants) was started and abandoned because the run used too much of the machine's memory; no figure from it is used here.

## Keeping it fixed

[tests/test_load_indexes.py](../tests/test_load_indexes.py) (6 tests, against Postgres as the request role) requires each statement's plan to be an index scan on the new index and to touch fewer than 20 buffers, requires the same statements without the indexes to read more than 40 and use neither index, and checks the answers are unchanged and still only the caller's own rows. With the two `create index` lines removed from the migration, 4 of the 6 failed ([output](test-runs/2026-12-09-load-test-regression-tests.txt)). The 449 existing tests that apply the migrations (the request role and tenant isolation suites, the backup and corpus suites) passed with it in place, 3 skipped; the full suite was not run.

No workflow runs this in CI: it needs a database loaded with the generated data and takes minutes, and Actions minutes are a shared pool.

## Run it

```bash
docker compose -f compose.yaml -f loadtest/compose.loadtest.yaml up -d --wait db
python loadtest/seed_load.py                       # about 5 seconds, writes loadtest/keys.json (git-ignored)
powershell -File loadtest/start_api.ps1 -LogDir loadtest/out
powershell -File loadtest/run_series.ps1 -K6 <path to k6.exe> -LevelList "1,10,50" -Duration 30 -Repeats 3 > loadtest/results/before-series.txt
python loadtest/explain.py > loadtest/results/before-explain.txt
cat migrations/030_read_path_indexes.sql | docker compose exec -T db psql -U analytics -d analytics   # then run the series and explain again
python loadtest/summarize.py loadtest/results/before-series.txt loadtest/results/after-series.txt
powershell -File loadtest/stop_api.ps1 -LogDir loadtest/out
docker compose -f compose.yaml -f loadtest/compose.loadtest.yaml down -v
```

`seed_load.py` drops and recreates the `public` schema of the local database, like the other seeds. `run_series.ps1` refuses to start a run when the machine's free memory is under 30 percent and refuses a level above 200 clients.
