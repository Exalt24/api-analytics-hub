# loadtest

The load test of the read API and the helpers around it. What was measured, what it found and what it cannot show: [docs/load-testing.md](../docs/load-testing.md).

| File | What it does |
|---|---|
| `compose.loadtest.yaml` | layered over `compose.yaml`: Postgres with `pg_stat_statements`, a 1 GB memory cap and `shared_buffers=64MB` |
| `seed_load.py` | drops and recreates the local `public` schema, applies every migration, writes 10 invented tenants (167,900 snapshots, 73,000 sync runs) and `keys.json` (git-ignored) |
| `start_api.ps1`, `stop_api.ps1` | start and stop one uvicorn worker on port 8000 the way `railway.json` does; stop kills only the process id start wrote |
| `read_mix.js` | the k6 script: the dashboard's read mix over every seeded tenant's viewer key |
| `run_series.ps1` | machine details, then each concurrency level and repeat with API, k6 and Postgres CPU time measured and the statements Postgres spent its time on; stops when free RAM is under 30 percent |
| `pg_top.py`, `explain.py`, `db_facts.py` | read-only: rank statements, EXPLAIN the three read queries as the request role, print row counts and indexes |
| `summarize.py` | the before and after table from two saved series |
| `results/` | the raw output of the 2026-12-09 run |

Needs [k6](https://k6.io/) (the run used v2.4.0, a single binary), Docker and the repository's `.venv`. Commands: the last section of [docs/load-testing.md](../docs/load-testing.md). Nothing here runs in CI.
