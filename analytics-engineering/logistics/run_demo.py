"""One end to end run of the logistics slice, printed as a record.

Real parts: Postgres (local container), BigQuery (the signed in account's sandbox project, load jobs and MERGE), the webhook receiver and the
monitor. Stand-ins: the 3PL sender (stand_in_3pl.py) and Pub/Sub (the emulator, PUBSUB_EMULATOR_HOST), and Slack (alerts/fake_slack.py).

    PUBSUB_EMULATOR_HOST=localhost:8681 AE_BQ_ACCESS_TOKEN=$(gcloud auth print-access-token) python analytics-engineering/logistics/run_demo.py --project <id>
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import threading
import uuid
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "alerts"))
import common  # noqa: E402
import generate  # noqa: E402
import monitor  # noqa: E402
import pg_to_bq  # noqa: E402
import webhook_receiver  # noqa: E402
from fake_slack import make_server as make_slack  # noqa: E402
from sinks import BigQuerySink  # noqa: E402
from stand_in_3pl import StandIn3PL  # noqa: E402
from stream_consumer import Consumer  # noqa: E402


def q(conn, sql, *a):
    with conn.cursor() as cur:
        cur.execute(sql, a)
        return cur.fetchall()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    ap.add_argument("--dataset", default="logi_demo_run")
    a = ap.parse_args()
    conn = common.connect()
    common.reset(conn)
    sink = BigQuerySink(a.project, a.dataset)
    for t in ("shipments", "inventory_movements", "stream_events"):
        sink.drop(t)

    ships, moves, snap, wrong = generate.load(conn, shipments=400, variances=6)
    print(f"1 source      shipments={ships} movements={moves} wms_rows={snap}; reconciliation mart: {q(conn, 'select status, count(*) from logi.mart_inventory_reconciliation group by 1 order by 1')}")

    srv = webhook_receiver.make_server(0, "demo-secret")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    tpl = StandIn3PL(f"http://127.0.0.1:{srv.server_address[1]}/", "demo-secret")
    codes, at = [], common.utcnow().isoformat()
    events = [{"event_type": "shipment.status_changed", "tenant_id": "acme", "data": {"shipment_id": f"shp-{i:05d}", "status": "delivered", "occurred_at": at}} for i in range(50)]
    codes += [tpl.deliver(f"del-{i}", ev) for i, ev in enumerate(events)]
    codes += [tpl.deliver(f"del-{i}", events[i]) for i in range(10)]  # the same deliveries again, as a sender that did not see the 200 would
    codes += [tpl.post_raw("del-bad", b"{}", signature="0" * 64) for _ in range(3)]
    print(f"2 webhooks    http codes: {dict((c, codes.count(c)) for c in sorted(set(codes)))}; raw events landed={q(conn, 'select count(*) from logi.raw_3pl_events')[0][0]} (50 unique deliveries, 10 redeliveries, 3 forged)")
    srv.shutdown()

    loaded = {t: pg_to_bq.sync_table(conn, sink, t) for t in ("shipments", "inventory_movements")}
    pg = {t: q(conn, f"select count(*) from logi.{t}")[0][0] for t in loaded}
    bqn = {t: sink.count(t) for t in loaded}
    print(f"3 pg to bq    first load rows={loaded}; postgres={pg}; bigquery={bqn}; match={pg == bqn}")
    with conn.cursor() as cur:
        cur.execute("update logi.shipments set status = 'returned', updated_at = now() where shipment_id = 'shp-00001'")
    conn.commit()
    again = {t: pg_to_bq.sync_table(conn, sink, t) for t in loaded}
    got = list(sink.client.query(f"select status from {sink.fq('shipments')} where shipment_id = 'shp-00001'").result())[0].status
    print(f"3 pg to bq    second run re-read the overlap rows={again}; bigquery counts={ {t: sink.count(t) for t in loaded} } (unchanged); the updated row reads '{got}' in BigQuery")

    from google.cloud import pubsub_v1
    pub, sub = pubsub_v1.PublisherClient(), pubsub_v1.SubscriberClient()
    tag = uuid.uuid4().hex[:6]
    topic, dlq = pub.topic_path("emu", f"ev-{tag}"), pub.topic_path("emu", f"dead-{tag}")
    path, dpath = sub.subscription_path("emu", f"ev-{tag}"), sub.subscription_path("emu", f"dead-{tag}")
    for t in (topic, dlq):
        pub.create_topic(request={"name": t})
    sub.create_subscription(request={"name": path, "topic": topic, "ack_deadline_seconds": 10})
    sub.create_subscription(request={"name": dpath, "topic": dlq})
    evs = [{"event_id": f"e-{i:04d}", "tenant_id": ("acme", "borealis", "cedar")[i % 3], "event_type": "in_transit", "shipment_id": f"shp-{i % 400:05d}", "event_ts": f"2026-12-{10 + i % 9}T10:00:00Z"} for i in range(300)]
    for d in evs + evs[:30] + [b"{broken", b"{}", b"[]", b"nope"]:
        pub.publish(topic, d if isinstance(d, bytes) else json.dumps(d).encode()).result()
    c = Consumer(sub, path, sink, lambda data, why: pub.publish(dlq, data, reason=why).result(), max_batch=100, max_age=5)
    handled, batches = 0, 0
    while (n := c.run_once(idle_exit=1.5)):
        handled += n
        batches += 1
    dead = sub.pull(request={"subscription": dpath, "max_messages": 20}, timeout=3).received_messages
    print(f"4 stream      messages handled={handled} in {batches} micro-batches; bigquery stream_events rows={sink.count('stream_events')} (300 unique, 30 duplicates collapsed); dead letters={len(dead)} reasons={sorted(m.message.attributes['reason'] for m in dead)}")
    for p in (path, dpath):
        sub.delete_subscription(request={"subscription": p})
    for t in (topic, dlq):
        pub.delete_topic(request={"topic": t})

    log = Path(tempfile.mkdtemp()) / "slack.jsonl"
    slack = make_slack(0, log)
    threading.Thread(target=slack.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{slack.server_address[1]}/services/T/B/x"
    now = common.utcnow()
    print(f"5 monitor     healthy pipeline: alerts={monitor.run(conn, url, now=now)}")
    with conn.cursor() as cur:  # break it: the 3PL goes quiet and the loader's next run fails
        cur.execute("update logi.raw_3pl_events set received_at = received_at - interval '5 hours'")
        cur.execute("insert into logi.pipeline_runs (pipeline, status, error, started_at, finished_at) values ('pg_to_bq:shipments','failed','RuntimeError: sink unavailable', now(), now())")
    conn.commit()
    sent = monitor.run(conn, url, now=common.utcnow())
    print(f"5 monitor     broken pipeline: alerts={sent}")
    for line in log.read_text().splitlines():
        print("              slack>", json.loads(line)["payload"]["text"])
    print(f"5 monitor     second run inside the cooldown: alerts={monitor.run(conn, url, now=common.utcnow() + timedelta(minutes=5))}")
    slack.shutdown()


if __name__ == "__main__":
    main()
