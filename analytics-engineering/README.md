# Analytics engineering

dbt Core models, a Cube semantic layer, a natural language query check, a reconciliation, an OpenMetadata glossary, a Looker Studio report and freshness alerts, all over the hub's sample figures. What ran where, the results and the limits are in [docs/analytics-engineering.md](../docs/analytics-engineering.md). Every figure is invented sample data and none of it ran for a client.

| Folder | What it holds |
|---|---|
| `data/` | the invented order, refund, customer and campaign rows (`generate_raw.py`), the loader for Postgres and BigQuery, and the Postgres against BigQuery comparison |
| `dbt/` | the dbt project (7 staging views, 4 marts, 66 tests, a freshness block), `mutation_check.py` that breaks each test once |
| `cube/` | the Cube model, its compose file and the REST API tests |
| `nlq/` | the 32 questions, the harness, its tests and the saved runs |
| `reconcile/` | the marts against the report numbers, its tests and its mutation check |
| `openmetadata/` | the documented compose (unchanged copy beside the edited one), the ingestion and the glossary script |
| `looker/` | the report's link and screenshots |
| `alerts/` | `dbt_alerts.py`, the stand-in Slack webhook and the tests |
| `aquatics/` | a seeded generator for an invented three-line aquatics company, the loader, per-company access and onboarding scripts, and their tests ([docs/aquatics-mart.md](../docs/aquatics-mart.md), [docs/second-company-onboarding.md](../docs/second-company-onboarding.md)) |
| `dbt_aquatics/` | the aquatics dbt project (16 staging views, 10 marts, 121 tests) and its `mutation_check.py` |
| `runs/` | the saved output of each run |

Quick start (Postgres only): start a `postgres:17-alpine` container named `ae-warehouse` on port 5441 with user, password `ae` and database `warehouse`, make the venv in `dbt/.venv`, then `python analytics-engineering/data/load_warehouse.py postgres` and `dbt build --profiles-dir .` from `dbt/`.

