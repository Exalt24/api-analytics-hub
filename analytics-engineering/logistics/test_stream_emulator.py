"""The micro-batch consumer against the Pub/Sub EMULATOR. Skipped unless PUBSUB_EMULATOR_HOST is set.

    docker run -d --name ae-pubsub-emu -p 8681:8681 thekevjames/gcloud-pubsub-emulator:latest
    PUBSUB_EMULATOR_HOST=localhost:8681 analytics-engineering/dbt/.venv/Scripts/python -m pytest analytics-engineering/logistics/test_stream_emulator.py -q
"""
from __future__ import annotations

import json
import os
import uuid

import pytest

from sinks import MemorySink
from stream_consumer import Consumer

pytestmark = pytest.mark.skipif(not os.environ.get("PUBSUB_EMULATOR_HOST"), reason="no Pub/Sub emulator (PUBSUB_EMULATOR_HOST)")
PROJECT = "emu-project"


def event(i, **kw):
    return {"event_id": f"e-{i:04d}", "tenant_id": "acme", "event_type": "in_transit", "shipment_id": f"s-{i}", "event_ts": "2026-12-19T10:00:00Z", **kw}


@pytest.fixture()
def bus():
    from google.cloud import pubsub_v1
    pub, sub = pubsub_v1.PublisherClient(), pubsub_v1.SubscriberClient()
    tag = uuid.uuid4().hex[:6]
    topic, dlq = pub.topic_path(PROJECT, f"events-{tag}"), pub.topic_path(PROJECT, f"dead-{tag}")
    path, dlq_path = sub.subscription_path(PROJECT, f"events-{tag}"), sub.subscription_path(PROJECT, f"dead-{tag}")
    for t in (topic, dlq):
        pub.create_topic(request={"name": t})
    sub.create_subscription(request={"name": path, "topic": topic, "ack_deadline_seconds": 10})
    sub.create_subscription(request={"name": dlq_path, "topic": dlq})
    yield pub, sub, topic, dlq, path, dlq_path
    for p in (path, dlq_path):
        sub.delete_subscription(request={"subscription": p})
    for t in (topic, dlq):
        pub.delete_topic(request={"topic": t})


def publish(pub, topic, items):
    futures = [pub.publish(topic, d if isinstance(d, bytes) else json.dumps(d).encode()) for d in items]
    for f in futures:
        f.result()


def drain(sub, path, n_max=50):
    got = sub.pull(request={"subscription": path, "max_messages": n_max}, timeout=3).received_messages
    if got:
        sub.acknowledge(request={"subscription": path, "ack_ids": [m.ack_id for m in got]})
    return [m.message for m in got]


def test_stream_loads_unique_events_dead_letters_bad_ones_and_leaves_nothing_behind(bus):
    pub, sub, topic, dlq, path, dlq_path = bus
    good = [event(i) for i in range(120)]
    publish(pub, topic, good + good[:20] + [b"{broken", {"event_id": "no-tenant"}, event(500, event_ts="not a time")])
    sink = MemorySink()

    def on_dead(data, why):
        pub.publish(dlq, data, reason=why).result()

    c = Consumer(sub, path, sink, on_dead, max_batch=40, max_age=5)
    handled = 0
    while (n := c.run_once(idle_exit=1.5)):
        handled += n
    assert handled == 143  # every message, duplicates included
    assert len(sink.rows("stream_events")) == 120
    reasons = sorted(m.attributes["reason"] for m in drain(sub, dlq_path))
    assert len(reasons) == 3 and "not json" in reasons and "bad event_ts" in reasons
    assert drain(sub, path) == []  # all acknowledged, nothing stuck


def test_a_sink_failure_leaves_the_messages_to_be_redelivered_then_loaded(bus):
    pub, sub, topic, dlq, path, _ = bus
    publish(pub, topic, [event(i) for i in range(10)])
    sink = MemorySink(fail_times=1)
    c = Consumer(sub, path, sink, lambda *a: None, max_batch=50, max_age=3)
    with pytest.raises(RuntimeError):
        c.run_once(idle_exit=1)
    assert sink.rows("stream_events") == {}
    assert c.run_once(idle_exit=1) == 10  # ack deadline reset to 0, so Pub/Sub hands them over again
    assert len(sink.rows("stream_events")) == 10
