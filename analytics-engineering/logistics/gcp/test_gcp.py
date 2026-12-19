"""Tests for the Cloud Storage landing step, the Beam pipeline and the Airflow DAG.

Each group skips itself when its dependency is missing, so the three can run in different environments. gcp/Dockerfile.dev builds one image with
Airflow, Beam and the Storage client, and gcp/run_dev.ps1 runs everything against the fake-gcs-server emulator.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import date
from pathlib import Path

import pytest

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))


def ev(i, **kw):
    return {"event_id": f"e-{i:03d}", "tenant_id": "acme", "event_type": "in_transit", "shipment_id": f"s-{i}", "event_ts": "2026-12-19T10:00:00Z", **kw}


# ---- Cloud Storage emulator ------------------------------------------------------------------------------------------------------------------

@pytest.fixture()
def gcs():
    if not os.environ.get("STORAGE_EMULATOR_HOST"):
        pytest.skip("no Cloud Storage emulator (STORAGE_EMULATOR_HOST)")
    from google.auth.credentials import AnonymousCredentials
    from google.cloud import storage
    client = storage.Client(project="emu", credentials=AnonymousCredentials())
    name = "logi-" + os.urandom(3).hex()
    client.create_bucket(name)
    yield client, name


def test_a_batch_lands_under_a_dated_prefix_and_reads_back(gcs):
    import gcs_landing
    client, bucket = gcs
    uri = gcs_landing.land_batch(client, bucket, date(2026, 12, 19), "b1", [ev(1), ev(2)])
    assert uri == f"gs://{bucket}/events/dt=2026-12-19/b1.ndjson"
    assert [json.loads(x)["event_id"] for x in gcs_landing.read_day(client, bucket, date(2026, 12, 19))] == ["e-001", "e-002"]
    assert gcs_landing.read_day(client, bucket, date(2026, 12, 20)) == []


def test_a_landed_batch_is_never_overwritten(gcs):
    import gcs_landing
    client, bucket = gcs
    gcs_landing.land_batch(client, bucket, date(2026, 12, 19), "b1", [ev(1)])
    with pytest.raises(FileExistsError):
        gcs_landing.land_batch(client, bucket, date(2026, 12, 19), "b1", [ev(9)])
    assert json.loads(gcs_landing.read_day(client, bucket, date(2026, 12, 19))[0])["event_id"] == "e-001"


def test_the_blob_name_is_pure():
    import gcs_landing
    assert gcs_landing.blob_name(date(2026, 1, 2), "x") == "events/dt=2026-01-02/x.ndjson"


# ---- Beam ------------------------------------------------------------------------------------------------------------------------------------

def test_beam_pipeline_validates_dedupes_and_dead_letters(tmp_path):
    pytest.importorskip("apache_beam")
    import beam_pipeline
    lines = [json.dumps(ev(1, event_ts="2026-12-19T09:00:00Z")), json.dumps(ev(1, event_ts="2026-12-19T11:00:00Z", event_type="delivered")), json.dumps(ev(2)),
             "{broken", json.dumps({"event_id": "x"}), json.dumps(ev(3, event_ts="soon"))]
    src = tmp_path / "in.ndjson"
    src.write_text("\n".join(lines) + "\n", encoding="utf-8")
    beam_pipeline.run(str(src), str(tmp_path / "out"))
    good = [json.loads(x) for x in (tmp_path / "out_good.ndjson").read_text().splitlines()]
    dead = [json.loads(x)["reason"] for x in (tmp_path / "out_dead.ndjson").read_text().splitlines()]
    assert sorted(r["event_id"] for r in good) == ["e-001", "e-002"]
    assert next(r for r in good if r["event_id"] == "e-001")["event_type"] == "delivered"  # the newest of the two e-001 rows
    assert sorted(dead) == sorted(["not json", "missing ['tenant_id', 'event_type', 'event_ts']", "bad event_ts"])


def test_beam_and_the_stream_consumer_accept_the_same_messages():
    pytest.importorskip("apache_beam")
    import beam_pipeline
    import stream_consumer
    for raw in (json.dumps(ev(1)), "{broken", json.dumps({"event_id": "x"}), json.dumps(ev(2, event_ts="nope"))):
        beam_out = list(beam_pipeline.Validate().process(raw))
        row, _ = stream_consumer.parse(raw.encode())
        assert (len(beam_out) == 1 and not hasattr(beam_out[0], "tag")) == (row is not None)


# ---- Airflow ---------------------------------------------------------------------------------------------------------------------------------

def test_the_dag_imports_and_parses_with_airflow():
    pytest.importorskip("airflow")
    from airflow.models import DagBag
    bag = DagBag(dag_folder=str(HERE / "airflow_dag.py"), include_examples=False)
    assert bag.import_errors == {}
    dag = bag.dags["logistics_daily"]
    assert [t.task_id for t in dag.topological_sort()] == ["land_events_in_gcs", "transform_with_beam", "load_to_bigquery", "check_pipeline_health"]
    assert dag.catchup is False and dag.max_active_runs == 1 and dag.default_args["retries"] >= 1
    assert dag.get_task("check_pipeline_health").trigger_rule == "all_done"  # the health check runs even when an earlier task failed
    assert dag.get_task("load_to_bigquery").upstream_task_ids == {"transform_with_beam"}


def test_a_dag_with_a_cycle_is_rejected_by_airflow(tmp_path):
    pytest.importorskip("airflow")
    from airflow.models import DagBag
    bad = tmp_path / "cyc.py"
    bad.write_text((HERE / "airflow_dag.py").read_text(encoding="utf-8").replace("land >> transform >> load >> health", "land >> transform >> load >> health >> land"), encoding="utf-8")
    assert DagBag(dag_folder=str(bad), include_examples=False).import_errors
