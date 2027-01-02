"""A Jira Cloud webhook receiver: `X-Hub-Signature` over the raw body, one claim per delivery, a dead letter and the same hash chained audit trail as the Asana and Linear receivers.

What the saved Atlassian page (docs/vendor-contract/jira/jira-webhooks.txt) says, and what this does about it:

  * Signature. "Jira Cloud will use your secret token to create a HMAC signature and include it in a X-Hub-Signature header, formatted as method=signature, as defined by WebSub." It is computed here over
    the RAW bytes before anything is parsed and compared in constant time. Only `sha256` is accepted: a method the sender picks must not be able to weaken the check. The page's published test vector
    is one of the tests.
  * Retry. A delivery is retried "up to five times" after 408, 409, 425, 429, a 5xx or a failed connection, 5 to 15 minutes apart. So a handler that fails is answered 500, one that keeps failing is
    dead lettered and answered 200, and there is no freshness window on `timestamp`: an honest retry arrives many minutes after the event.
  * Identity. `X-Atlassian-Webhook-Identifier` "is unique within a Jira Cloud tenant and is the same across retries", so it is the claim key, which is also what stops a replay. A delivery without it
    is keyed by the SHA-256 of its body.
  * Secret. It is chosen when the webhook is made and cannot be read back, so it is stored with `Ledger.register_hook` then `set_hook_secret`.
"""
from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any, Mapping

from .errors import ApiError
from .jira import DONE, status_category
from .ledger import Ledger
from .webhook import MAX_BODY, Handler, Reply, sign

PREFIX = "sha256="
EVENTS = ("jira:issue_updated", "jira:issue_deleted")


class JiraWebhookReceiver:
    def __init__(self, ledger: Ledger, handler: Handler):
        self.ledger, self.handler = ledger, handler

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
        header = (h.get("x-hub-signature") or "").strip()
        signature = header[len(PREFIX):].lower() if header.startswith(PREFIX) else ""
        if not signature or not hmac.compare_digest(sign(secret, body).encode("ascii"), signature.encode("utf-8")):
            self.ledger.audit("receiver", "refused_bad_signature", hook_id, "signature %s" % ("missing" if not header else "wrong"))
            return Reply(401)
        try:
            event = json.loads(body.decode("utf-8"))
            if not isinstance(event, dict):
                raise ValueError("the body is not an object")
        except (ValueError, UnicodeDecodeError) as exc:
            self.ledger.audit("receiver", "refused_malformed_body", hook_id, type(exc).__name__)
            return Reply(400)
        identifier = (h.get("x-atlassian-webhook-identifier") or "").strip()
        key = "jira:" + (identifier or hashlib.sha256(body).hexdigest())
        claim = self.ledger.claim_event(key, hook_id, body.decode("utf-8"))
        if claim == "duplicate":
            self.ledger.audit("receiver", "duplicate_delivery", key[:40])
            return Reply(200)
        if claim == "running":
            self.ledger.audit("receiver", "delivery_still_running", key[:40])
            return Reply(503)
        try:
            self.handler(event)
        except Exception as exc:  # noqa: BLE001 - any handler failure is a failed try, whatever its type
            status = self.ledger.fail_event(key, "%s: %s" % (type(exc).__name__, exc))
            self.ledger.audit("receiver", "event_failed" if status == "failed" else "event_dead_lettered", key[:40], type(exc).__name__)
            return Reply(500 if status == "failed" else 200)
        self.ledger.finish_event(key)
        self.ledger.audit("receiver", "event_handled", key[:40], str(event.get("webhookEvent")))
        return Reply(200)


class JiraResolutionHandler:
    """Keep the ticket ledger in step with what people do to the issues in Jira.

    `jira:issue_updated` carries the issue in the shape Get issue returns: a status in the "done" category marks the ledger ticket closed, so the same failure coming back REOPENS it, and any other
    category marks it open. `jira:issue_deleted` forgets the ticket, so the next failure makes a new one. An issue this ledger has no ticket for is ignored, and so is every other event.
    """

    def __init__(self, ledger: Ledger, client: Any, sink_name: str = "jira"):
        self.ledger, self.client, self.sink_name = ledger, client, sink_name

    def __call__(self, event: dict[str, Any]) -> None:
        kind = event.get("webhookEvent")
        if kind not in EVENTS:
            return
        issue = event.get("issue") or {}
        row = self.ledger.ticket_by_ref(self.sink_name, str(issue.get("id", "")))
        if row is None:
            return
        fp = row["fingerprint"]
        if kind == "jira:issue_deleted":
            self.ledger.forget_ticket(fp)
            self.ledger.audit("handler", "ticket_deleted_in_jira", fp)
            return
        category = status_category(issue)
        if not category:
            try:
                category = status_category(self.client.get_issue(row["ref"]))
            except ApiError as exc:
                if exc.status != 404:
                    raise
                self.ledger.forget_ticket(fp)
                self.ledger.audit("handler", "ticket_gone_in_jira", fp)
                return
        state = "closed" if category == DONE else "open"
        if state != row["state"]:
            self.ledger.set_ticket_state(fp, state)
            self.ledger.audit("handler", "ticket_%s_in_jira" % state, fp)
