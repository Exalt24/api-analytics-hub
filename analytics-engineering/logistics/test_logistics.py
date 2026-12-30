"""Tests for the logistics slice. They need the local Postgres (LOGI_DSN, default port 5452) and skip when it is not up.

    docker run -d --name ae-logistics-pg -e POSTGRES_PASSWORD=pw -e POSTGRES_DB=logi -p 5452:5432 postgres:17-alpine
    analytics-engineering/dbt/.venv/Scripts/python -m pytest analytics-engineering/logistics -q
"""
from __future__ import annotations

import json
import random
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psycopg2
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "alerts"))
import common  # noqa: E402
import generate  # noqa: E402
import monitor  # noqa: E402
import pg_to_bq  # noqa: E402
import stream_consumer  # noqa: E402
import webhook_receiver  # noqa: E402
from fake_slack import make_server as make_slack  # noqa: E402
from sinks import SPECS, MemorySink  # noqa: E402
from stand_in_3pl import StandIn3PL  # noqa: E402

SECRET = "test-secret"
NOW = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)


@pytest.fixture()
def conn():
    try:
        c = common.connect()
    except psycopg2.OperationalError:
        pytest.skip("local Postgres on LOGI_DSN is not running")
    common.reset(c)
    yield c
    c.close()


def serve(server):
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def shipment_event(sid="shp-1", status="in_transit", at="2026-12-19T10:00:00+00:00", tenant="acme"):
    return {"event_type": "shipment.status_changed", "tenant_id": tenant, "data": {"shipment_id": sid, "status": status, "occurred_at": at, "carrier": "fastlane"}}


def count(conn, sql, *args):
    with conn.cursor() as cur:
        cur.execute(sql, args)
        return cur.fetchone()[0]


# ---- 3PL webhook receiver -------------------------------------------------------------------------------------------------------------------------

@pytest.fixture()
def hook(conn):
    srv = serve(webhook_receiver.make_server(0, SECRET))
    yield StandIn3PL(f"http://127.0.0.1:{srv.server_address[1]}/", SECRET), srv
    srv.shutdown()


def test_valid_delivery_is_stored_and_projected(conn, hook):
    tpl, _ = hook
    assert tpl.deliver("d-1", shipment_event()) == 200
    assert count(conn, "select count(*) from logi.raw_3pl_events") == 1
    assert count(conn, "select status from logi.shipments where shipment_id = 'shp-1'") == "in_transit"


def test_a_redelivered_event_is_a_duplicate_not_a_second_row(conn, hook):
    tpl, _ = hook
    body = json.dumps(shipment_event()).encode()
    assert tpl.post_raw("d-1", body) == 200 and json.loads(tpl.last_body) == {"status": "stored"}
    assert tpl.post_raw("d-1", body) == 200 and json.loads(tpl.last_body) == {"status": "duplicate"}  # told so, not silently re-applied
    assert count(conn, "select count(*) from logi.raw_3pl_events") == 1
    assert count(conn, "select count(*) from logi.shipments") == 1


def test_bad_signature_is_refused_and_writes_nothing(conn, hook):
    tpl, _ = hook
    assert tpl.post_raw("d-1", json.dumps(shipment_event()).encode(), signature="0" * 64) == 401
    assert tpl.post_raw("d-2", json.dumps(shipment_event()).encode(), signature="") == 401
    assert count(conn, "select count(*) from logi.raw_3pl_events") == 0


def test_a_body_changed_after_signing_is_refused(conn, hook):
    tpl, _ = hook
    ts = str(int(time.time()))
    good = json.dumps(shipment_event()).encode()
    sig = webhook_receiver.sign(SECRET, ts, good)
    assert tpl.post_raw("d-1", good.replace(b"in_transit", b"delivered"), timestamp=ts, signature=sig) == 401


def test_a_stale_timestamp_is_refused_even_with_a_valid_signature(conn, hook):
    tpl, _ = hook
    body = json.dumps(shipment_event()).encode()
    old = str(int(time.time()) - 3600)
    assert tpl.post_raw("d-1", body, timestamp=old, signature=webhook_receiver.sign(SECRET, old, body)) == 400
    assert count(conn, "select count(*) from logi.raw_3pl_events") == 0


@pytest.mark.parametrize("event", [{"event_type": "nope", "tenant_id": "a", "data": {}}, {"event_type": "inventory.adjusted", "tenant_id": "a", "data": {"sku": "x"}}, ["list"]])
def test_an_invalid_event_is_a_400_and_not_stored(conn, hook, event):
    tpl, _ = hook
    assert tpl.deliver("d-9", event) == 400
    assert count(conn, "select count(*) from logi.raw_3pl_events") == 0


def test_out_of_order_status_never_moves_a_shipment_backwards(conn, hook):
    tpl, _ = hook
    tpl.deliver("d-2", shipment_event(status="delivered", at="2026-12-19T11:00:00+00:00"))
    tpl.deliver("d-1", shipment_event(status="in_transit", at="2026-12-19T10:00:00+00:00"))
    assert count(conn, "select status from logi.shipments where shipment_id = 'shp-1'") == "delivered"
    assert count(conn, "select count(*) from logi.raw_3pl_events") == 2


def test_inventory_events_are_idempotent_by_movement_id(conn, hook):
    tpl, _ = hook
    ev = {"event_type": "inventory.adjusted", "tenant_id": "acme", "data": {"movement_id": "m-1", "sku": "SKU-001", "warehouse": "WH-CEB", "qty": -4, "occurred_at": "2026-12-19T10:00:00+00:00"}}
    tpl.deliver("d-1", ev)
    tpl.deliver("d-2", ev)  # a different delivery carrying the same movement
    assert count(conn, "select count(*) from logi.inventory_movements") == 1
    assert count(conn, "select sum(qty) from logi.inventory_movements") == -4


def test_the_sender_retries_a_5xx_with_the_same_delivery_id():
    seen = []

    class Flaky(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):  # noqa: N802
            self.rfile.read(int(self.headers["Content-Length"]))
            seen.append(self.headers["X-Delivery-Id"])
            self.send_response(503 if len(seen) < 3 else 200)
            self.send_header("Content-Length", "0")
            self.end_headers()

    srv = serve(ThreadingHTTPServer(("127.0.0.1", 0), Flaky))
    assert StandIn3PL(f"http://127.0.0.1:{srv.server_address[1]}/", SECRET).deliver("d-7", shipment_event()) == 200
    assert seen == ["d-7", "d-7", "d-7"]
    srv.shutdown()


def test_a_database_failure_is_a_500_and_leaves_no_half_written_event(conn, hook):
    tpl, _ = hook
    with conn.cursor() as cur:
        cur.execute("alter table logi.shipments add constraint no_returns check (status <> 'returned')")
    conn.commit()
    assert tpl.deliver("d-1", shipment_event(status="returned")) == 500
    assert count(conn, "select count(*) from logi.raw_3pl_events") == 0  # the raw row rolled back with the projection


# ---- logistics reconciliation mart ----------------------------------------------------------------------------------------------------------------

def test_reconciliation_mart_finds_exactly_the_planted_variances(conn):
    ships, moves, snap, wrong = generate.load(conn, shipments=300, variances=6)
    with conn.cursor() as cur:
        cur.execute("select tenant_id, sku, warehouse from logi.mart_inventory_reconciliation where status = 'variance'")
        found = set(cur.fetchall())
        cur.execute("select count(*) from logi.mart_inventory_reconciliation where status = 'match'")
        matched = cur.fetchone()[0]
    assert found == wrong and matched == snap - 6


def test_reconciliation_mart_flags_rows_missing_on_either_side(conn):
    generate.load(conn, shipments=20, variances=0)
    with conn.cursor() as cur:
        cur.execute("delete from logi.wms_snapshot where sku = 'SKU-001' and tenant_id = 'acme' and warehouse = 'WH-CEB'")
        cur.execute("insert into logi.wms_snapshot values ('acme', 'SKU-999', 'WH-CEB', 5, now())")
    conn.commit()
    with conn.cursor() as cur:
        cur.execute("select status, sku from logi.mart_inventory_reconciliation where status <> 'match' order by 2")
        assert cur.fetchall() == [("missing_in_wms", "SKU-001"), ("missing_in_ledger", "SKU-999")]


# ---- incremental load: property test --------------------------------------------------------------------------------------------------------------

def source_state(conn):
    with conn.cursor() as cur:
        cur.execute("select shipment_id, status, updated_at from logi.shipments")
        return {r[0]: (r[1], r[2]) for r in cur.fetchall()}


def sink_state(sink):
    return {k: (v["status"], v["updated_at"]) for k, v in sink.rows("shipments").items()}


def world(conn, rng: random.Random, steps: int, sink: MemorySink, lookback: timedelta, late_commits: bool = True):
    """Random steps: new rows, updates, late committed rows (updated_at behind the newest one already loaded), sink failures, loader runs."""
    clock = NOW - timedelta(days=1)
    newest = clock  # the newest updated_at in the source; a late commit lands a little BEHIND it, after a load may already have passed it
    n = 0
    for _ in range(steps):
        clock += timedelta(minutes=rng.randint(1, 20))
        act = rng.choice(["insert", "insert", "update", "late", "load", "load", "fail"])
        with conn.cursor() as cur:
            if act == "insert" or (act in ("update", "late") and n == 0):
                n += 1
                newest = clock
                cur.execute("insert into logi.shipments values (%s,'acme','fastlane','label_created','o','d',%s,%s)", (f"s-{n:04d}", clock, clock))
            elif act == "update":
                newest = clock
                cur.execute("update logi.shipments set status = %s, updated_at = %s where shipment_id = %s", (rng.choice(["in_transit", "delivered"]), clock, f"s-{rng.randint(1, n):04d}"))
            elif act == "late" and late_commits:
                n += 1
                cur.execute("insert into logi.shipments values (%s,'acme','fastlane','in_transit','o','d',%s,%s)", (f"s-{n:04d}", newest - timedelta(minutes=2), newest - timedelta(minutes=2)))
        conn.commit()
        if act == "fail":
            sink.fail_times = 1
        if act in ("load", "fail"):
            try:
                pg_to_bq.sync_table(conn, sink, "shipments", batch=rng.choice([3, 7, 50]), lookback=lookback)
            except RuntimeError:
                pass
    sink.fail_times = 0
    pg_to_bq.sync_table(conn, sink, "shipments", batch=5, lookback=lookback)


@pytest.mark.parametrize("seed", range(12))
def test_after_any_history_the_warehouse_equals_the_source(conn, seed):
    sink = MemorySink()
    world(conn, random.Random(seed), 60, sink, lookback=timedelta(minutes=5))
    assert sink_state(sink) == source_state(conn)


def test_a_second_run_with_nothing_new_loads_only_the_overlap_and_changes_nothing(conn):
    sink = MemorySink()
    world(conn, random.Random(3), 40, sink, lookback=timedelta(minutes=5))
    before = sink_state(sink)
    pg_to_bq.sync_table(conn, sink, "shipments")
    assert sink_state(sink) == before


def test_without_a_webhook_the_health_check_prints_its_alerts_and_records_none(conn, capsys):
    with conn.cursor() as cur:
        cur.execute("insert into logi.pipeline_runs (pipeline, status, error) values ('pg_to_bq:shipments', 'failed', 'boom')")
    conn.commit()
    assert monitor.run(conn, "") == []
    assert "pg_to_bq:shipments failed: boom" in capsys.readouterr().out
    with conn.cursor() as cur:
        cur.execute("select count(*) from logi.alert_state")
        assert cur.fetchone()[0] == 0
    assert monitor.post("", "x") is False


def test_every_table_the_scheduled_load_names_has_a_source_in_postgres(conn):
    """The DAG once asked for every warehouse table, stream_events included, which only the Pub/Sub consumer writes, so its load task failed on every run."""
    sink = MemorySink()
    for name in pg_to_bq.SOURCE_TABLES:
        assert pg_to_bq.sync_table(conn, sink, name) == 0
    assert set(SPECS) - set(pg_to_bq.SOURCE_TABLES) == {"stream_events"}


def test_mutation_control_without_the_lookback_a_late_commit_is_lost(conn):
    """If the overlap window is removed, the property test must turn red: some seeded world loses a row."""
    lost = 0
    for seed in range(12):
        common.reset(conn)
        sink = MemorySink()
        world(conn, random.Random(seed), 60, sink, lookback=timedelta(0))
        lost += sink_state(sink) != source_state(conn)
    assert lost > 0


def test_a_failed_load_does_not_move_the_watermark_and_is_logged(conn):
    with conn.cursor() as cur:
        cur.execute("insert into logi.shipments values ('s-1','acme','c','label_created','o','d',%s,%s)", (NOW, NOW))
    conn.commit()
    sink = MemorySink(fail_times=1)
    with pytest.raises(RuntimeError):
        pg_to_bq.sync_table(conn, sink, "shipments")
    assert count(conn, "select count(*) from logi.load_state") == 0
    assert count(conn, "select status from logi.pipeline_runs order by run_id desc limit 1") == "failed"
    assert pg_to_bq.sync_table(conn, sink, "shipments") == 1
    assert "s-1" in sink.rows("shipments")


# ---- pipeline health monitor ----------------------------------------------------------------------------------------------------------------------

@pytest.fixture()
def slack(tmp_path):
    log = tmp_path / "slack.jsonl"
    srv = serve(make_slack(0, log))
    yield f"http://127.0.0.1:{srv.server_address[1]}/services/T/B/x", log
    srv.shutdown()


def posts(log: Path):
    return [json.loads(line)["payload"]["text"] for line in log.read_text().splitlines()] if log.exists() else []


def healthy(conn, now=NOW):
    """Events every 10 minutes for 8 hours, one good run a few minutes ago, warehouse caught up."""
    with conn.cursor() as cur:
        for i in range(48):
            cur.execute("insert into logi.raw_3pl_events (delivery_id, tenant_id, event_type, payload, received_at) values (%s,'acme','shipment.status_changed','{}',%s)", (f"d-{i}", now - timedelta(minutes=10 * i + 1)))
        cur.execute("insert into logi.shipments values ('s-1','acme','c','in_transit','o','d',%s,%s)", (now - timedelta(minutes=20), now - timedelta(minutes=20)))
        cur.execute("insert into logi.pipeline_runs (pipeline, status, rows_loaded, started_at, finished_at) values ('pg_to_bq:shipments','ok',1,%s,%s)", (now - timedelta(minutes=6), now - timedelta(minutes=5)))
        cur.execute("insert into logi.load_state values ('pg_to_bq:shipments', %s, 's-1')", (now - timedelta(minutes=20),))
    conn.commit()


def test_a_healthy_pipeline_posts_nothing(conn, slack):
    url, log = slack
    healthy(conn)
    assert monitor.run(conn, url, now=NOW) == [] and posts(log) == []


def test_breaking_the_pipeline_is_seen_as_an_alert(conn, slack):
    """The pipeline stops landing events and its last load fails: freshness, volume and run alerts all fire, and each says what broke."""
    url, log = slack
    healthy(conn)
    later = NOW + timedelta(hours=3)
    with conn.cursor() as cur:
        cur.execute("insert into logi.pipeline_runs (pipeline, status, error, started_at, finished_at) values ('pg_to_bq:shipments','failed','RuntimeError: sink unavailable',%s,%s)", (later, later))
    conn.commit()
    sent = monitor.run(conn, url, now=later)
    assert {"fresh:acme", "volume", "run:pg_to_bq:shipments", "stale:pg_to_bq:shipments"} <= set(sent)
    text = " ".join(posts(log))
    assert "No 3PL event for acme" in text and "sink unavailable" in text and "fell to 0" in text


def test_warehouse_lag_alerts_when_the_watermark_trails_the_source(conn, slack):
    url, log = slack
    healthy(conn)
    with conn.cursor() as cur:
        cur.execute("update logi.load_state set watermark_ts = %s", (NOW - timedelta(hours=2),))
    conn.commit()
    assert monitor.run(conn, url, now=NOW) == ["lag:shipments"]


def test_the_same_alert_is_not_repeated_inside_the_cooldown_but_returns_after_it(conn, slack):
    url, log = slack
    healthy(conn)
    later = NOW + timedelta(hours=3)
    first = monitor.run(conn, url, now=later)
    assert first and monitor.run(conn, url, now=later + timedelta(minutes=30)) == []
    assert set(monitor.run(conn, url, now=later + timedelta(hours=2))) >= {"fresh:acme"}


def test_an_alert_that_could_not_be_posted_is_retried_next_run(conn, slack):
    url, log = slack
    healthy(conn)
    later = NOW + timedelta(hours=3)
    assert monitor.run(conn, "http://127.0.0.1:9/services/none", now=later) == []  # nothing listening: not recorded as sent
    assert "fresh:acme" in monitor.run(conn, url, now=later)


def test_alert_keys_are_per_tenant_so_one_tenants_alert_does_not_hide_another(conn, slack):
    url, log = slack
    healthy(conn)
    with conn.cursor() as cur:
        cur.execute("insert into logi.raw_3pl_events (delivery_id, tenant_id, event_type, payload, received_at) values ('b-1','borealis','shipment.status_changed','{}',%s)", (NOW - timedelta(hours=5),))
    conn.commit()
    assert monitor.run(conn, url, now=NOW) == ["fresh:borealis"]


# ---- stream consumer: batch rules (the emulator tests are in test_stream_emulator.py) ---------------------------------------------------------------

class Msg:
    def __init__(self, ack_id, data):
        self.ack_id, self.data = ack_id, data if isinstance(data, bytes) else json.dumps(data).encode()


def ev(i, **kw):
    return {"event_id": f"e-{i}", "tenant_id": "acme", "event_type": "in_transit", "shipment_id": "s-1", "event_ts": "2026-12-19T10:00:00Z", **kw}


def test_batch_loads_valid_dedupes_and_dead_letters_the_rest():
    sink, dead = MemorySink(), []
    msgs = [Msg("a1", ev(1)), Msg("a2", ev(1)), Msg("a3", ev(2)), Msg("a4", b"not json"), Msg("a5", {"event_id": "x"}), Msg("a6", ev(3, event_ts="yesterday"))]
    ack = stream_consumer.process_batch(msgs, sink, lambda d, why: dead.append(why))
    assert ack == ["a1", "a2", "a3", "a4", "a5", "a6"]
    assert set(sink.rows("stream_events")) == {"e-1", "e-2"}
    assert dead == ["not json", "missing ['tenant_id', 'event_type', 'event_ts']", "bad event_ts"]


def test_a_sink_failure_acks_nothing_and_a_replay_does_not_duplicate():
    sink, msgs = MemorySink(fail_times=1), [Msg("a1", ev(1)), Msg("a2", ev(2))]
    with pytest.raises(RuntimeError):
        stream_consumer.process_batch(msgs, sink, lambda *a: None)
    assert sink.rows("stream_events") == {}
    assert stream_consumer.process_batch(msgs, sink, lambda *a: None) == ["a1", "a2"]
    stream_consumer.process_batch(msgs, sink, lambda *a: None)  # redelivery after a successful load
    assert len(sink.rows("stream_events")) == 2


def test_specs_cover_every_column_the_sinks_load():
    for spec in SPECS.values():
        names = [c for c, _ in spec.columns]
        assert spec.key in names and spec.ts_field in names and set(spec.cluster) <= set(names)


def test_the_carriers_own_words_are_translated_and_a_backwards_step_is_refused_but_kept(conn, hook):
    tpl, _ = hook
    assert tpl.deliver("d-1", shipment_event(status="DELIVERED", at="2026-12-19T10:00:00+00:00")) == 200
    assert count(conn, "select status from logi.shipments where shipment_id = 'shp-1'") == "delivered"
    assert tpl.deliver("d-2", shipment_event(status="PICKED_UP", at="2026-12-19T12:00:00+00:00")) == 200
    assert "delivered -> in_transit" in json.loads(tpl.last_body)["refused"]
    assert count(conn, "select status from logi.shipments where shipment_id = 'shp-1'") == "delivered"
    assert count(conn, "select count(*) from logi.raw_3pl_events") == 2
    assert tpl.deliver("d-3", shipment_event(status="LOST_IN_SPACE")) == 400


def test_a_pick_never_takes_stock_below_zero(conn, hook):
    tpl, _ = hook

    def move(movement, qty, reason):
        return {"event_type": "inventory.adjusted", "tenant_id": "acme",
                "data": {"movement_id": movement, "sku": "SKU-9", "warehouse": "WH-CEB", "qty": qty, "reason": reason, "occurred_at": "2026-12-19T10:00:00+00:00"}}

    assert tpl.deliver("d-1", move("m-1", 5, "receipt")) == 200
    assert tpl.deliver("d-2", move("m-2", -6, "pick")) == 200 and "pick 6 with 5 on hand" in json.loads(tpl.last_body)["refused"]
    assert tpl.deliver("d-3", move("m-3", -5, "pick")) == 200 and json.loads(tpl.last_body) == {"status": "stored"}
    assert count(conn, "select sum(qty) from logi.inventory_movements where sku = 'SKU-9'") == 0
