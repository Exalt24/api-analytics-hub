"""Pub/Sub to warehouse micro-batch consumer.

It pulls messages until a batch holds `max_batch` of them or `max_age` seconds have passed, validates each one, merges the valid ones into the warehouse
in ONE load job plus a keep-newest-per-key upsert, and acknowledges the batch only AFTER the upsert succeeded. So:
  - a sink failure leaves the messages unacknowledged and Pub/Sub redelivers them (nothing is lost, the upsert keeps the redelivery from duplicating rows);
  - a duplicate message (same event_id, which Pub/Sub's at least once delivery produces) collapses to one row;
  - a message that is not a valid event is published to a dead letter topic with the reason and then acknowledged, so one bad message cannot block the stream.
The tests run it against the Pub/Sub EMULATOR (Docker image thekevjames/gcloud-pubsub-emulator, PUBSUB_EMULATOR_HOST), not the real service.
Warehouse writes are load jobs, not streaming inserts: BigQuery's free sandbox does not allow streaming inserts, and micro-batch loads are also cheaper.
"""
from __future__ import annotations

import json
import time
from datetime import datetime

from sinks import SPECS

REQUIRED = ("event_id", "tenant_id", "event_type", "event_ts")


def parse(data: bytes) -> tuple[dict | None, str | None]:
    try:
        ev = json.loads(data)
    except ValueError:
        return None, "not json"
    if not isinstance(ev, dict):
        return None, "not an object"
    missing = [k for k in REQUIRED if not ev.get(k)]
    if missing:
        return None, f"missing {missing}"
    try:
        ts = datetime.fromisoformat(str(ev["event_ts"]).replace("Z", "+00:00"))
    except ValueError:
        return None, "bad event_ts"
    return {"event_id": str(ev["event_id"]), "tenant_id": str(ev["tenant_id"]), "event_type": str(ev["event_type"]), "shipment_id": ev.get("shipment_id"),
            "event_ts": ts, "payload": json.dumps(ev, sort_keys=True)}, None


def process_batch(messages: list, sink, on_dead) -> list[str]:
    """messages: objects with .ack_id and .data. Returns the ack ids that are safe to acknowledge. Raises if the sink fails (nothing acked)."""
    rows, ack, dead = [], [], []
    for m in messages:
        row, why = parse(m.data)
        (rows.append(row) if row else dead.append((m, why)))
        ack.append(m.ack_id)
    if rows:
        sink.merge(SPECS["stream_events"], rows)  # raises on failure, before any ack is returned
    for m, why in dead:
        on_dead(m.data, why)  # a dead letter that cannot be published also raises, so it is redelivered rather than dropped
    return ack


class Consumer:
    def __init__(self, subscriber, subscription: str, sink, on_dead, max_batch: int = 100, max_age: float = 2.0):
        self.sub, self.path, self.sink, self.on_dead = subscriber, subscription, sink, on_dead
        self.max_batch, self.max_age = max_batch, max_age
        self.loaded = self.dead = 0

    def run_once(self, idle_exit: float = 1.5) -> int:
        """Collect one micro-batch and load it. Returns how many messages it handled (0 when the subscription stayed empty)."""
        start, idle_since, batch = time.time(), time.time(), []
        while len(batch) < self.max_batch and time.time() - start < self.max_age:
            resp = self.sub.pull(request={"subscription": self.path, "max_messages": self.max_batch - len(batch)}, timeout=2)
            got = [m for m in resp.received_messages]
            if got:
                idle_since = time.time()
                batch += [type("M", (), {"ack_id": g.ack_id, "data": g.message.data}) for g in got]
            elif time.time() - idle_since > idle_exit:
                break
        if not batch:
            return 0
        dead_before = self.dead

        def dead(data, why):
            self.on_dead(data, why)
            self.dead += 1
        try:
            ack = process_batch(batch, self.sink, dead)
        except Exception:
            self.dead = dead_before
            self.sub.modify_ack_deadline(request={"subscription": self.path, "ack_ids": [m.ack_id for m in batch], "ack_deadline_seconds": 0})
            raise
        self.sub.acknowledge(request={"subscription": self.path, "ack_ids": ack})
        self.loaded += len(ack) - (self.dead - dead_before)
        return len(batch)
