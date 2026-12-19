"""A Dagster pipeline over the analytics engineering layer: raw load, dbt build, reconciliation.

Three assets in a line. `raw_tables` loads the raw schema, `dbt_marts` builds the four marts and runs the 66 tests, `reconciliation` compares the marts with
the report numbers. A failed dbt test or an unexplained variance fails the run, and the failure carries the name of the test or the figure. A schedule runs the job
daily at 22:00 UTC, which is six in the morning in Manila.

    cd analytics-engineering/orchestration
    .venv/Scripts/dagster dev -f pipeline.py          # UI on http://127.0.0.1:3000
    .venv/Scripts/python -m pytest test_pipeline.py -q

The warehouse is the throwaway Postgres container from docs/analytics-engineering.md (port 5441). dbt runs from its own virtualenv (`DBT_BIN` overrides the path).
"""
import json
import os
import subprocess
import sys
from pathlib import Path

from dagster import (
    AssetExecutionContext,
    AssetSelection,
    DefaultScheduleStatus,
    Definitions,
    Failure,
    MaterializeResult,
    ScheduleDefinition,
    asset,
    define_asset_job,
)

HERE = Path(__file__).resolve().parent
AE = HERE.parent
DBT_DIR = AE / "dbt"
DBT_BIN = os.environ.get("DBT_BIN", str(DBT_DIR / ".venv" / ("Scripts" if os.name == "nt" else "bin") / "dbt"))
PG_DSN = os.environ.get("AE_PG_DSN", "postgresql://ae:ae@127.0.0.1:5441/warehouse")


def _run(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=900)


def failed_nodes(run_results: dict) -> list[str]:
    """The unique ids of every dbt node that did not succeed (a failed test, an errored model, a skipped one)."""
    ok = {"success", "pass"}
    return [r["unique_id"] for r in run_results.get("results", []) if r.get("status") not in ok]


@asset(group_name="analytics")
def raw_tables(context: AssetExecutionContext) -> MaterializeResult:
    """Load every raw table into the warehouse's `raw` schema."""
    proc = _run([sys.executable, str(AE / "data" / "load_warehouse.py"), "postgres", "--dsn", PG_DSN, "--schema", "raw"], AE.parent)
    context.log.info(proc.stdout[-2000:])
    if proc.returncode != 0:
        raise Failure(description="the raw load failed", metadata={"stderr": proc.stderr[-1500:]})
    return MaterializeResult(metadata={"loader_output": proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else ""})


@asset(deps=[raw_tables], group_name="analytics")
def dbt_marts(context: AssetExecutionContext) -> MaterializeResult:
    """Run `dbt build` (models and tests). Any node that is not a success fails the asset, and the node ids are in the failure."""
    proc = _run([DBT_BIN, "build", "--profiles-dir", ".", "--target", "pg"], DBT_DIR)
    context.log.info(proc.stdout[-3000:])
    results_path = DBT_DIR / "target" / "run_results.json"
    if not results_path.exists():
        raise Failure(description="dbt wrote no run_results.json", metadata={"stderr": proc.stderr[-1500:], "stdout": proc.stdout[-1500:]})
    results = json.loads(results_path.read_text(encoding="utf-8"))
    bad = failed_nodes(results)
    if bad:
        raise Failure(description=f"dbt build: {len(bad)} node(s) not successful", metadata={"failed_nodes": bad[:20]})
    return MaterializeResult(metadata={"nodes_passed": len(results["results"]), "dbt_exit_code": proc.returncode})


@asset(deps=[dbt_marts], group_name="analytics")
def reconciliation(context: AssetExecutionContext) -> MaterializeResult:
    """Compare the marts with the report numbers. The script exits 1 on an unexplained variance, and that fails the asset."""
    proc = _run([sys.executable, str(AE / "reconcile" / "reconcile.py")], AE.parent)
    context.log.info(proc.stdout[-3000:])
    if proc.returncode != 0:
        raise Failure(description="reconciliation found a variance it cannot explain", metadata={"report": proc.stdout[-2500:]})
    return MaterializeResult(metadata={"summary": proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else ""})


daily_analytics_pipeline = define_asset_job("daily_analytics_pipeline", selection=AssetSelection.groups("analytics"))

daily_schedule = ScheduleDefinition(
    job=daily_analytics_pipeline,
    cron_schedule="0 22 * * *",
    default_status=DefaultScheduleStatus.STOPPED,
)

defs = Definitions(assets=[raw_tables, dbt_marts, reconciliation], jobs=[daily_analytics_pipeline], schedules=[daily_schedule])
