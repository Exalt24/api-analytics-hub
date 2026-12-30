"""A webhook receiver for 3PL (third party logistics) events: it checks the signature, drops stale and replayed deliveries, lands the raw event and projects it.

Contract (the common webhook convention, not one vendor's): every POST carries X-Delivery-Id, X-Timestamp (unix seconds) and
X-Signature = hex HMAC-SHA256 over "<timestamp>.<raw body>" with the shared secret. The receiver answers
  401 bad or missing signature, 400 stale timestamp or a body that is not a valid event, 200 {"status": "stored"} for a new delivery,
  200 {"status": "duplicate"} for a delivery id it already holds (the sender retries, so a duplicate is normal and must not fail).
A new event is written to logi.raw_3pl_events and projected into logi.shipments or logi.inventory_movements in ONE transaction, so a crash
cannot leave a raw row without its projection. The projection is decided by the two bounded contexts in domain/: the carrier's words are translated
first (an unknown status is a 400), a Shipment only moves forward along the legal path, and a pick never takes stock below zero. An event a rule
refuses is still kept raw and answered 200 with "refused", since sending it again cannot change the answer.

    python analytics-engineering/logistics/webhook_receiver.py --port 9120 --secret <secret>
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import sys
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "domain"))
import acl  # noqa: E402
import inventory  # noqa: E402
import shipping  # noqa: E402
from common import connect, utcnow  # noqa: E402

MAX_SKEW_SECONDS = 300
EVENT_TYPES = {"shipment.status_changed", "inventory.adjusted"}


def sign(secret: str, timestamp: str, body: bytes) -> str:
    return hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()


def validate(event: dict) -> str | None:
    if not isinstance(event, dict) or event.get("event_type") not in EVENT_TYPES:
        return "unknown event_type"
    if not event.get("tenant_id") or not isinstance(event.get("data"), dict):
        return "tenant_id and data are required"
    d = event["data"]
    need = ("shipment_id", "status", "occurred_at") if event["event_type"] == "shipment.status_changed" else ("movement_id", "sku", "warehouse", "qty", "occurred_at")
    missing = [k for k in need if k not in d]
    if missing:
        return f"missing {missing}"
    if event["event_type"] == "shipment.status_changed":
        if domain_status(d["status"]) is None:
            return "unknown status"
        try:
            datetime.fromisoformat(str(d["occurred_at"]).replace("Z", "+00:00"))
        except ValueError:
            return "bad occurred_at"
    return None


def domain_status(word) -> str | None:
    """The domain's word for a status, whether the sender used its own or the carrier's."""
    if str(word) in shipping.LEGAL:
        return str(word)
    return acl.CARRIER_STATUS.get(str(word).upper())


def project(cur, delivery_id: str, event: dict) -> str | None:
    """Apply one event to the tables. Returns why a domain rule refused it, or None."""
    d, t = event["data"], event["tenant_id"]
    if event["event_type"] == "shipment.status_changed":
        status, at = domain_status(d["status"]), datetime.fromisoformat(str(d["occurred_at"]).replace("Z", "+00:00"))
        cur.execute(
            """insert into logi.shipments (shipment_id, tenant_id, carrier, status, origin, destination, created_at, updated_at)
               values (%s, %s, %s, %s, %s, %s, %s, %s) on conflict (shipment_id) do nothing""",
            (d["shipment_id"], t, d.get("carrier", "unknown"), status, d.get("origin", "unknown"), d.get("destination", "unknown"), at, at))
        if cur.rowcount:
            return None
        cur.execute("select tenant_id, status, updated_at from logi.shipments where shipment_id = %s for update", (d["shipment_id"],))
        owner, held, updated = cur.fetchone()
        shipment = shipping.Shipment(d["shipment_id"], owner, held, updated)
        try:
            shipment.apply(delivery_id, status, at)
        except shipping.IllegalTransition as exc:
            return str(exc)
        if shipment.status != held:
            cur.execute("update logi.shipments set status = %s, updated_at = %s where shipment_id = %s", (shipment.status, shipment.updated_at, d["shipment_id"]))
    else:
        if d.get("reason") == "pick" and int(d["qty"]) < 0:
            # one pick at a time per stock line, so two cannot both take the last units
            cur.execute("select pg_advisory_xact_lock(hashtext(%s))", (f"{t}|{d['sku']}|{d['warehouse']}",))
            cur.execute("select coalesce(sum(qty), 0) from logi.inventory_movements where tenant_id = %s and sku = %s and warehouse = %s and movement_id <> %s",
                        (t, d["sku"], d["warehouse"], d["movement_id"]))
            ledger = inventory.StockLedger(t, d["sku"], d["warehouse"], on_hand=int(cur.fetchone()[0]))
            try:
                ledger.pick(d["movement_id"], -int(d["qty"]), str(d.get("shipment_id")))
            except inventory.InsufficientStock as exc:
                return str(exc)
        cur.execute(
            """insert into logi.inventory_movements (movement_id, tenant_id, sku, warehouse, qty, reason, shipment_id, moved_at, updated_at)
               values (%s, %s, %s, %s, %s, %s, %s, %s, %s) on conflict (movement_id) do nothing""",
            (d["movement_id"], t, d["sku"], d["warehouse"], int(d["qty"]), d.get("reason", "adjustment"), d.get("shipment_id"), d["occurred_at"], d["occurred_at"]))


def make_server(port: int, secret: str, dsn: str | None = None) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # keep test output quiet
            pass

        def _reply(self, code: int, payload: dict):
            out = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def do_GET(self):  # noqa: N802
            if self.path == "/healthz":  # liveness and readiness probe target
                return self._reply(200, {"status": "ok"})
            self._reply(404, {"error": "not_found"})

        def do_POST(self):  # noqa: N802
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            ts, sig, delivery = self.headers.get("X-Timestamp", ""), self.headers.get("X-Signature", ""), self.headers.get("X-Delivery-Id", "")
            if not (ts and sig and delivery) or not hmac.compare_digest(sig, sign(secret, ts, body)):
                return self._reply(401, {"error": "bad_signature"})
            try:
                if abs(time.time() - int(ts)) > MAX_SKEW_SECONDS:
                    return self._reply(400, {"error": "stale_timestamp"})
                event = json.loads(body)
            except ValueError:
                return self._reply(400, {"error": "bad_body"})
            problem = validate(event)
            if problem:
                return self._reply(400, {"error": problem})
            conn = connect(dsn)
            try:
                with conn.cursor() as cur:
                    cur.execute("insert into logi.raw_3pl_events (delivery_id, tenant_id, event_type, payload, received_at) values (%s,%s,%s,%s,%s) on conflict (delivery_id) do nothing",
                                (delivery, event["tenant_id"], event["event_type"], json.dumps(event), utcnow()))
                    if cur.rowcount == 0:
                        conn.rollback()
                        return self._reply(200, {"status": "duplicate"})
                    refused = project(cur, delivery, event)
                conn.commit()
            except Exception as exc:  # the sender retries on 5xx, so nothing is half written
                conn.rollback()
                return self._reply(500, {"error": type(exc).__name__})
            finally:
                conn.close()
            self._reply(200, {"status": "stored", **({"refused": refused} if refused else {})})

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=9120)
    ap.add_argument("--secret", required=True)
    a = ap.parse_args()
    make_server(a.port, a.secret).serve_forever()
