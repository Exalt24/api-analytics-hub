"""Airflow DAG for the logistics slice: land events in Cloud Storage, transform them with the Beam pipeline, load BigQuery, check pipeline health.

Cloud Composer is Google's managed Airflow and runs a DAG file like this one from its bucket; this file has NOT been deployed to Composer (that needs a
Google Cloud project with billing). `gcp/run_dag.ps1` runs all four tasks for real with Airflow in Docker, and the tests import and parse the file and
check its shape. The task callables import their work lazily, so parsing the DAG needs only Airflow. Beam runs in the interpreter named by
BEAM_PYTHON when it lives apart from Airflow's.
"""
from __future__ import annotations

import os
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from airflow import DAG
from airflow.operators.python import PythonOperator


BUCKET = os.environ.get("LANDING_BUCKET", "logistics-landing")


def _land(ds, **ctx):
    """Copy the day's raw 3PL deliveries from the operational Postgres into Cloud Storage as one NDJSON batch."""
    import json
    from google.cloud import storage
    from common import connect
    from gcs_landing import land_batch
    with connect().cursor() as cur:
        cur.execute("select delivery_id, tenant_id, event_type, payload, received_at from logi.raw_3pl_events where received_at::date = %s", (ds,))
        rows = [{"event_id": r[0], "tenant_id": r[1], "event_type": r[2], "event_ts": r[4].isoformat(), "payload": json.dumps(r[3], sort_keys=True)} for r in cur.fetchall()]
    land_batch(storage.Client(), BUCKET, date.fromisoformat(ds), f"pg-{ds}", rows)


def _transform(ds, **ctx):
    """Validate, dead letter and keep the newest row per event with the Beam pipeline."""
    subprocess.run([os.environ.get("BEAM_PYTHON", sys.executable), str(Path(__file__).with_name("beam_pipeline.py")),
                    "--input", f"gs://{BUCKET}/events/dt={ds}/*.ndjson", "--output", f"gs://{BUCKET}/clean/dt={ds}/events"], check=True)


def _load(**ctx):
    """Move the operational tables to BigQuery with the watermark loader."""
    from common import connect
    from pg_to_bq import SOURCE_TABLES, sync_table
    from sinks import BigQuerySink
    conn, sink = connect(), BigQuerySink(os.environ["GCP_PROJECT"], os.environ.get("BQ_DATASET", "logi_demo"))
    for name in SOURCE_TABLES:
        sync_table(conn, sink, name)


def _health(**ctx):
    """Post an alert when events are stale, volume dropped or a load failed."""
    from common import connect
    from monitor import run
    run(connect(), os.environ.get("SLACK_WEBHOOK_URL", ""))


default_args = {"owner": "logistics-data", "retries": 2, "retry_delay": timedelta(minutes=5), "execution_timeout": timedelta(minutes=30)}

with DAG(
    dag_id="logistics_daily",
    description="Land, transform, load and check the logistics events",
    start_date=datetime(2026, 12, 1),
    schedule="0 22 * * *",
    catchup=False,
    max_active_runs=1,
    default_args=default_args,
    tags=["logistics"],
) as dag:
    land = PythonOperator(task_id="land_events_in_gcs", python_callable=_land)
    transform = PythonOperator(task_id="transform_with_beam", python_callable=_transform)
    load = PythonOperator(task_id="load_to_bigquery", python_callable=_load)
    health = PythonOperator(task_id="check_pipeline_health", python_callable=_health, trigger_rule="all_done")
    land >> transform >> load >> health
