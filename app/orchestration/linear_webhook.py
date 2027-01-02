"""A Linear webhook receiver: `Linear-Signature` over the raw body, the `webhookTimestamp` freshness window, one claim per delivery, a dead letter and the same hash chained audit trail.

What the saved Linear page (docs/vendor-contract/linear/linear-webhooks.txt) says, and what this does about it:

  * Signature. "Linear sends a Linear-Signature HTTP header with every webhook request. This header contains a hex-encoded HMAC-SHA256 signature of the raw body contents, signed using the webhook's
    signing secret." It is computed here over the RAW bytes before anything is parsed, compared in constant time, and a delivery with no signature, a signature that is not hex or a wrong one is
    refused with 401 and nothing in it is read.
  * Freshness. "The parsed JSON body has a webhookTimestamp field with a UNIX timestamp, in milliseconds ... We recommend that you verify it's within a minute of the time your system sees it to guard
    against replay attacks." A body with no numeric timestamp, or one more than `max_skew_ms` (60,000) from this machine's clock in EITHER direction, is refused with 401 (the page's own example answers
    401). The signature is checked first, so a stale answer is only ever given to a delivery that really was signed.
  * Answer. A consumer "will respond ... with a HTTP 200"; a delivery that "takes longer than 5 seconds (5000ms) to respond, or responds with a non-200 HTTP status code" is retried "a maximum of 3 times"
    after 1 minute, 1 hour and 6 hours. So a delivery is claimed before it is handled, a repeat of a handled one is answered 200 without handling it again, a handler that fails is answered 500 so Linear
    retries, and one that keeps failing is dead lettered after five tries and answered 200 so Linear stops.
  * Identity. `Linear-Delivery` is "A UUID (v4) that uniquely identifies this payload", so it is the claim key; a delivery without it is keyed by the SHA-256 of its body.
  * Secret. Linear never calls the URL first (no handshake): the signing secret is chosen by us and given to `webhookCreate`, so it is stored with `Ledger.register_hook` then `set_hook_secret` before the
    webhook is created.

UNSTATED by the saved page, and so this code's own choice: whether a retry carries a new delivery id and a new timestamp (a retry an hour later carries a timestamp an hour old if it does not, and is
refused as stale; the receiver does not guess), the largest body it will read (1 MiB), and that a type other than the ones the handler knows is simply recorded as handled.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Any, Callable, Mapping

from .errors import ApiError
from .ledger import Ledger
from .webhook import MAX_BODY, Reply, Handler, sign

MAX_SKEW_MS = 60_000


def delivery_key(delivery_id: str | None, body: bytes) -> str:
    return "linear:" + (delivery_id.strip() if delivery_id and delivery_id.strip() else hashlib.sha256(body).hexdigest())


class LinearWebhookReceiver:
    def __init__(self, ledger: Ledger, handler: Handler, *, max_skew_ms: int = MAX_SKEW_MS, clock: Callable[[], float] = time.time):
        self.ledger, self.handler, self.max_skew_ms, self.clock = ledger, handler, max_skew_ms, clock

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
        secret = hook["secret"]
        if secret is None:
            self.ledger.audit("receiver", "refused_no_secret", hook_id)
            return Reply(401)
        signature = (h.get("linear-signature") or "").strip()
        if not signature or not hmac.compare_digest(sign(secret, body), signature.lower()):
            self.ledger.audit("receiver", "refused_bad_signature", hook_id, "signature %s" % ("missing" if not signature else "wrong"))
            return Reply(401)
        try:
            event = json.loads(body.decode("utf-8"))
            if not isinstance(event, dict):
                raise ValueError("the body is not an object")
            stamp = event["webhookTimestamp"]
            if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
                raise ValueError("webhookTimestamp is not a number")
        except (ValueError, KeyError, UnicodeDecodeError) as exc:
            self.ledger.audit("receiver", "refused_malformed_body", hook_id, type(exc).__name__)
            return Reply(400)
        skew = abs(self.clock() * 1000.0 - stamp)
        if skew > self.max_skew_ms:
            self.ledger.audit("receiver", "refused_stale", hook_id, "%.0f s from now" % (skew / 1000.0))
            return Reply(401)
        key = delivery_key(h.get("linear-delivery"), body)
        claim = self.ledger.claim_event(key, hook_id, body.decode("utf-8"))
        if claim == "duplicate":
            self.ledger.audit("receiver", "duplicate_delivery", key[:24])
            return Reply(200)
        if claim == "running":
            self.ledger.audit("receiver", "delivery_still_running", key[:24])
            return Reply(503)
        try:
            self.handler(event)
        except Exception as exc:  # noqa: BLE001 - any handler failure is a failed try, whatever its type
            status = self.ledger.fail_event(key, "%s: %s" % (type(exc).__name__, exc))
            self.ledger.audit("receiver", "event_failed" if status == "failed" else "event_dead_lettered", key[:24], type(exc).__name__)
            return Reply(500 if status == "failed" else 200)
        self.ledger.finish_event(key)
        self.ledger.audit("receiver", "event_handled", key[:24], "%s %s" % (event.get("action"), event.get("type")))
        return Reply(200)


class LinearResolutionHandler:
    """Keep the ticket ledger in step with what people do to the issues in Linear.

    An `Issue` data change event carries the issue, including its `state` (with `type`): `update` with a closed state type marks the ledger ticket closed so the same failure coming back REOPENS it;
    `update` with an open type marks it open; `remove` forgets it so the next failure makes a new issue. An event for an issue this ledger has no ticket for is ignored, and so is every other type.
    """

    def __init__(self, ledger: Ledger, client: Any, sink_name: str = "linear", closed_types: tuple[str, ...] = ("completed", "canceled")):
        self.ledger, self.client, self.sink_name, self.closed_types = ledger, client, sink_name, closed_types

    def __call__(self, event: dict[str, Any]) -> None:
        if event.get("type") != "Issue" or event.get("action") not in ("update", "remove"):
            return
        data = event.get("data") or {}
        row = self.ledger.ticket_by_ref(self.sink_name, str(data.get("id", "")))
        if row is None:
            return
        fp = row["fingerprint"]
        if event["action"] == "remove":
            self.ledger.forget_ticket(fp)
            self.ledger.audit("handler", "ticket_deleted_in_linear", fp)
            return
        state_type = (data.get("state") or {}).get("type")
        if state_type is None:
            try:
                state_type = self.client.get_issue(row["ref"])["state"]["type"]
            except ApiError as exc:
                if getattr(exc, "not_found", False):
                    self.ledger.forget_ticket(fp)
                    self.ledger.audit("handler", "ticket_gone_in_linear", fp)
                    return
                raise
        state = "closed" if state_type in self.closed_types else "open"
        if state != row["state"]:
            self.ledger.set_ticket_state(fp, state)
            self.ledger.audit("handler", "ticket_%s_in_linear" % state, fp)
