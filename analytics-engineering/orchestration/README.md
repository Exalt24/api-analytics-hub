# Dagster pipeline

`pipeline.py` is a Dagster code location with three assets in a line and a daily schedule.

| Asset | Does | Fails when |
|---|---|---|
| `raw_tables` | loads the raw schema with `data/load_warehouse.py` | the loader exits non-zero |
| `dbt_marts` | `dbt build` on the `pg` target (11 models, 66 tests), then reads `target/run_results.json` | any node is not a success, and the failure lists the node ids |
| `reconciliation` | `reconcile/reconcile.py` against the report numbers | an unexplained variance (the script exits 1) |

`daily_analytics_pipeline` is the job over all three, and `daily_schedule` runs it at 22:00 UTC (six in the morning in Manila). The schedule is created stopped.

```bash
cd analytics-engineering/orchestration
python -m venv .venv && .venv/Scripts/pip install dagster dagster-webserver pytest psycopg2-binary
.venv/Scripts/dagster dev -f pipeline.py          # UI on http://127.0.0.1:3000
.venv/Scripts/python -m pytest test_pipeline.py -q
```

The tests need the throwaway Postgres warehouse on port 5441 and the dbt virtualenv from [docs/analytics-engineering.md](../../docs/analytics-engineering.md). They run the real assets: a full run gives 77 passing dbt nodes and a reconciliation, a duplicated raw order fails `dbt_marts`, and a $912 variance planted in a mart fails `reconciliation`; each of those two is put back afterwards by a fresh run.

**Breakages checked by hand** (each edit made to `pipeline.py`, the suite run, the edit undone): dbt failures ignored, the edge from `dbt_marts` to `reconciliation` removed, the reconciliation exit code ignored, and a failed dbt test counted as a success. Each turned at least one test red (4 of 4 caught).

Limits: it runs against the sample store's invented data on one Postgres container, the BigQuery target is not wired in, and the schedule was never left running.
