"""Tests for the Dagster pipeline. They run the real assets against the throwaway Postgres warehouse (port 5441) and the dbt virtualenv, so they need both.

  docker run -d --name ae-warehouse -e POSTGRES_USER=ae -e POSTGRES_PASSWORD=ae -e POSTGRES_DB=warehouse -p 127.0.0.1:5441:5432 postgres:17-alpine
  .venv/Scripts/python -m pytest test_pipeline.py -q
"""
from __future__ import annotations

import psycopg2
import pytest
from dagster import AssetKey, materialize

import pipeline as P

ALL = [P.raw_tables, P.dbt_marts, P.reconciliation]


@pytest.fixture(scope="module")
def conn():
    c = psycopg2.connect(P.PG_DSN)
    c.autocommit = True
    yield c
    c.close()


def run(selection=None):
    return materialize(ALL, selection=selection, raise_on_error=False)


def failure_text(result) -> str:
    """Every failure event of a run as one string: its message and the metadata the asset attached."""
    out = []
    for ev in result.get_step_failure_events():
        err = ev.event_specific_data.error
        out.append(err.message)
        cause = err.cause.message if err.cause else ""
        out.append(cause)
    return "\n".join(out)


def test_the_graph_is_a_line_raw_then_dbt_then_reconciliation():
    graph = P.defs.resolve_asset_graph()
    assert graph.get(AssetKey("dbt_marts")).parent_keys == {AssetKey("raw_tables")}
    assert graph.get(AssetKey("reconciliation")).parent_keys == {AssetKey("dbt_marts")}
    assert graph.get(AssetKey("raw_tables")).parent_keys == set()


def test_the_schedule_runs_the_job_daily_at_22_utc():
    assert P.daily_schedule.cron_schedule == "0 22 * * *"
    assert P.daily_schedule.job_name == "daily_analytics_pipeline"


def test_failed_nodes_names_only_what_did_not_succeed():
    rr = {"results": [{"unique_id": "model.a", "status": "success"}, {"unique_id": "test.b", "status": "fail"},
                      {"unique_id": "test.c", "status": "pass"}, {"unique_id": "model.d", "status": "skipped"},
                      {"unique_id": "model.e", "status": "error"}]}
    assert P.failed_nodes(rr) == ["test.b", "model.d", "model.e"]


def test_a_full_run_loads_builds_and_reconciles():
    result = run()
    assert result.success, failure_text(result)
    dbt = result.asset_materializations_for_node("dbt_marts")[0]
    assert dbt.metadata["nodes_passed"].value == 77  # 11 models and 66 tests, as the Postgres run in docs/analytics-engineering.md
    assert result.asset_materializations_for_node("reconciliation")


def test_a_duplicate_raw_order_fails_the_dbt_asset_and_names_the_test(conn):
    ok = run()
    assert ok.success, failure_text(ok)
    with conn.cursor() as cur:
        cur.execute("insert into raw.orders select * from raw.orders where order_id = (select min(order_id) from raw.orders)")
    try:
        bad = run(selection=[P.dbt_marts])
        assert not bad.success, "a duplicated order did not fail the run"
        assert "not successful" in failure_text(bad)
    finally:
        restored = run()
        assert restored.success, failure_text(restored)


def test_a_planted_912_dollar_variance_fails_the_reconciliation_asset(conn):
    ok = run()
    assert ok.success, failure_text(ok)
    with conn.cursor() as cur:
        cur.execute(
            "update analytics.fct_orders set line_gross_cents = line_gross_cents + 91200, line_net_cents = line_net_cents + 91200 "
            "where order_line_id = (select min(order_line_id) from analytics.fct_orders where order_date between '2026-09-01' and '2026-09-30')"
        )
    try:
        bad = run(selection=[P.reconciliation])
        assert not bad.success, "a planted variance did not fail the run"
        assert "variance it cannot explain" in failure_text(bad)
    finally:
        restored = run()
        assert restored.success, failure_text(restored)
