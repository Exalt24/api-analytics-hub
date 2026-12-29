"""The Jira webhook receiver: the signature (with Atlassian's published test vector), one claim per delivery, retries, the dead letter and a real HTTP delivery."""
from __future__ import annotations

import hashlib
import json
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.connectors.jira_fake import FakeJira  # noqa: E402
from app.orchestration.jira_webhook import JiraWebhookReceiver  # noqa: E402
from app.orchestration.ledger import MAX_ATTEMPTS, Ledger  # noqa: E402
from app.orchestration.webhook import MAX_BODY, serve, sign  # noqa: E402

SECRET = "a-made-up-webhook-secret"


class Rig:
    def __init__(self):
        self.ledger = Ledger()
        self.ledger.register_hook("h1")
        self.ledger.set_hook_secret("h1", SECRET)
        self.handled: list[dict] = []
        self.fail = False
        self.receiver = JiraWebhookReceiver(self.ledger, self.handle)

    def handle(self, event):
        if self.fail:
            raise RuntimeError("boom")
        self.handled.append(event)

    def send(self, body: bytes = b'{"webhookEvent": "jira:issue_updated"}', *, signature: str | None = None, identifier: str | None = "d-1", hook: str = "h1"):
        headers = {"X-Hub-Signature": "sha256=" + sign(SECRET, body) if signature is None else signature}
        if identifier:
            headers["X-Atlassian-Webhook-Identifier"] = identifier
        return self.receiver.handle(hook, headers, body).status


@pytest.fixture
def rig():
    return Rig()


def test_atlassians_published_test_vector_verifies():
    """The secret, the payload ("Hello World!") and the signature are the ones printed on the saved webhooks page."""
    ledger = Ledger()
    ledger.register_hook("v")
    ledger.set_hook_secret("v", "It's a Secret to Everybody")
    reply = JiraWebhookReceiver(ledger, lambda e: None).handle("v", {"X-Hub-Signature": "sha256=a4771c39fbe90f317c7824e83ddef3caae9cb3d976c214ace1f2937e133263c9"}, b"Hello World!")
    assert reply.status == 400, "a right signature reaches the JSON parse; a wrong one is a 401"
    page = (Path(__file__).resolve().parents[1] / "docs" / "vendor-contract" / "jira" / "jira-webhooks.txt").read_text(encoding="utf-8")
    assert "a4771c39fbe90f317c7824e83ddef3caae9cb3d976c214ace1f2937e133263c9" in page


@pytest.mark.parametrize("signature", ["", "sha256=", "sha256=00", "sha1=abc", "sha256=" + "é" * 64])
def test_no_signature_or_a_wrong_one_is_401_and_nothing_is_read(rig, signature):
    assert rig.send(signature=signature) == 401 and not rig.handled and not rig.ledger.events()


def test_the_signature_is_over_the_raw_bytes_and_only_the_sha256_method_is_accepted(rig):
    body = b'{ "webhookEvent" : "jira:issue_updated" }'
    assert rig.send(body, signature="sha256=" + sign(SECRET, json.dumps(json.loads(body)).encode())) == 401
    assert rig.send(body, signature=sign(SECRET, body)) == 401
    assert rig.send(body, signature="sha256=" + sign(SECRET, body).upper()) == 200


def test_a_retry_with_the_same_identifier_is_answered_200_and_handled_once(rig):
    assert rig.send() == 200 and rig.send() == 200
    assert len(rig.handled) == 1


def test_a_delivery_with_no_identifier_is_keyed_by_its_body(rig):
    one, two = b'{"webhookEvent": "a"}', b'{"webhookEvent": "b"}'
    assert [rig.send(one, identifier=None), rig.send(two, identifier=None), rig.send(one, identifier=None)] == [200, 200, 200]
    assert [e["webhookEvent"] for e in rig.handled] == ["a", "b"]
    assert rig.ledger.events()[0]["event_key"] == "jira:" + hashlib.sha256(one).hexdigest()


def test_a_failing_handler_is_answered_500_so_jira_retries_then_dead_lettered_with_200(rig):
    rig.fail = True
    statuses = [rig.send() for _ in range(MAX_ATTEMPTS)]
    assert statuses == [500] * (MAX_ATTEMPTS - 1) + [200]
    assert len(rig.ledger.events("dead")) == 1


def test_an_unknown_hook_a_retired_one_a_huge_body_and_junk_are_refused(rig):
    assert rig.send(hook="nope") == 404
    assert rig.send(b"x" * (MAX_BODY + 1)) == 413
    assert rig.send(b"[1]") == 400 and rig.send(b"\xff\xfe") == 400
    rig.ledger.register_hook("h2")
    assert rig.send(hook="h2") == 401
    rig.ledger.retire_hook("h1")
    assert rig.send() == 410
    assert not rig.handled


def test_a_signed_delivery_over_real_http_reaches_the_handler(rig):
    server = serve(rig.receiver, port=0, prefix="jira")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = "http://127.0.0.1:%d/hooks/jira/h1" % server.server_address[1]
        event = {"webhookEvent": "jira:issue_updated", "issue": {"id": "10001"}}
        assert FakeJira.deliver(url, event, SECRET) == 200
        assert FakeJira.deliver(url, event, "another secret") == 401
    finally:
        server.shutdown()
        server.server_close()
    assert [e["issue"]["id"] for e in rig.handled] == ["10001"]
