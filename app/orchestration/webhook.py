"""An Asana webhook receiver: the X-Hook-Secret handshake, X-Hook-Signature verification, one claim per event, a dead letter and an audit trail.

What the saved Asana pages (docs/vendor-contract/asana/asana-webhooks-guide.txt) say, and what this does about it:

  * Handshake. Asana POSTs to the target with an `X-Hook-Secret` header; the target must answer 200 or 204 with the same header. The secret signs every later delivery. Here a handshake is
    accepted only for a hook id this process registered itself (`Ledger.register_hook`) and that has no secret yet, so a stranger who finds the URL cannot plant or replace a secret. The
    same secret again is answered the same way (a retried handshake); a different one is refused and audited.
  * Signature. Each event delivery carries `X-Hook-Signature`: "a SHA256 HMAC signature computed on the request body using the shared secret". It is computed over the RAW bytes of the body,
    before any parsing, and compared in constant time. A delivery with no signature or a wrong one is refused with 401 and nothing in it is read.
  * Heartbeat. Asana sends an empty `events` list every eight hours and at the handshake; a webhook that does not answer it for 24 hours is deleted. It is answered 200 like any delivery.
  * Retry. Asana resends a delivery that did not answer 200 or 204 within 10 seconds, for up to 24 hours. So an event is claimed by a key before it is handled, a repeat of a handled event is
    answered 200 without handling it again, and an event whose handler keeps failing is dead lettered after five tries and answered 200 so Asana stops resending it. Returning 410 for a retired
    hook tells Asana to delete the webhook.
  * Asana events carry no id, so the key is the SHA-256 of the event's own canonical JSON (the same change, redelivered, is byte for byte the same event).

UNSTATED by the saved pages, and so this code's own choice: the largest body it will read (1 MiB).
"""
from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from .ledger import Ledger

MAX_BODY = 1024 * 1024
Handler = Callable[[dict[str, Any]], None]


@dataclass
class Reply:
    status: int
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""


def sign(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def event_key(event: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(event, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")).hexdigest()


class AsanaWebhookReceiver:
    def __init__(self, ledger: Ledger, handler: Handler):
        self.ledger = ledger
        self.handler = handler

    def handle(self, hook_id: str, headers: Mapping[str, str], body: bytes) -> Reply:
        h = {k.lower(): v for k, v in headers.items()}
        hook = self.ledger.hook(hook_id)
        if hook is None:
            self.ledger.audit("receiver", "refused_unknown_hook", hook_id[:40])
            return Reply(404)
        if hook["state"] == "retired":
            return Reply(410)
        if len(body) > MAX_BODY:
            self.ledger.audit("receiver", "refused_too_large", hook_id, "%d bytes" % len(body))
            return Reply(413)
        if "x-hook-secret" in h:
            return self._handshake(hook_id, hook["secret"], h["x-hook-secret"])
        return self._delivery(hook_id, hook["secret"], h.get("x-hook-signature"), body)

    def _handshake(self, hook_id: str, stored: str | None, offered: str) -> Reply:
        if not offered:
            self.ledger.audit("receiver", "refused_handshake_empty", hook_id)
            return Reply(400)
        if stored is None:
            self.ledger.set_hook_secret(hook_id, offered)
            self.ledger.audit("receiver", "handshake_accepted", hook_id)
            return Reply(200, {"X-Hook-Secret": offered})
        if hmac.compare_digest(stored, offered):
            self.ledger.audit("receiver", "handshake_repeated", hook_id)
            return Reply(200, {"X-Hook-Secret": stored})
        self.ledger.audit("receiver", "refused_handshake_other_secret", hook_id)
        return Reply(403)

    def _delivery(self, hook_id: str, secret: str | None, signature: str | None, body: bytes) -> Reply:
        if secret is None:
            self.ledger.audit("receiver", "refused_before_handshake", hook_id)
            return Reply(401)
        if not signature or not hmac.compare_digest(sign(secret, body), signature.strip()):
            self.ledger.audit("receiver", "refused_bad_signature", hook_id, "signature %s" % ("missing" if not signature else "wrong"))
            return Reply(401)
        try:
            parsed = json.loads(body.decode("utf-8"))
            events = parsed["events"]
            if not isinstance(events, list) or not all(isinstance(e, dict) for e in events):
                raise ValueError("events is not a list of objects")
        except (ValueError, KeyError, TypeError, UnicodeDecodeError) as exc:
            self.ledger.audit("receiver", "refused_malformed_body", hook_id, type(exc).__name__)
            return Reply(400)
        if not events:
            self.ledger.audit("receiver", "heartbeat", hook_id)
            return Reply(200)
        retry_later = False
        for event in events:
            key = event_key(event)
            claim = self.ledger.claim_event(key, hook_id, json.dumps(event, sort_keys=True))
            if claim == "duplicate":
                self.ledger.audit("receiver", "duplicate_event", key[:16])
                continue
            if claim == "running":
                self.ledger.audit("receiver", "event_still_running", key[:16])
                retry_later = True
                continue
            try:
                self.handler(event)
            except Exception as exc:  # noqa: BLE001 - any handler failure is a failed try, whatever its type
                status = self.ledger.fail_event(key, "%s: %s" % (type(exc).__name__, exc))
                self.ledger.audit("receiver", "event_failed" if status == "failed" else "event_dead_lettered", key[:16], type(exc).__name__)
                retry_later = retry_later or status == "failed"
                continue
            self.ledger.finish_event(key)
            self.ledger.audit("receiver", "event_handled", key[:16], "%s %s" % (event.get("action"), (event.get("resource") or {}).get("resource_type")))
        return Reply(500 if retry_later else 200)


def serve(receiver: Any, host: str = "127.0.0.1", port: int = 8765, prefix: str = "asana"):  # pragma: no cover - exercised by the real run and tests/test_orch_webhook_http.py
    """A threaded standard library HTTP server: POST /hooks/<prefix>/<hook_id> (prefix asana, or linear for the Linear receiver). Returns the server; call serve_forever() and shutdown()."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a: Any) -> None:
            pass

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(min(length, MAX_BODY + 1)) if length else b""
            parts = self.path.split("?")[0].strip("/").split("/")
            if len(parts) != 3 or parts[:2] != ["hooks", prefix]:
                reply = Reply(404)
            else:
                reply = receiver.handle(parts[2], dict(self.headers.items()), body)
            self.send_response(reply.status)
            for k, v in reply.headers.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(reply.body)))
            self.end_headers()
            self.wfile.write(reply.body)

    return ThreadingHTTPServer((host, port), H)
