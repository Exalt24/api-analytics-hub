"""The Linear webhook receiver: signature over the raw body, the timestamp window, one claim per delivery, dead letter, audit trail, and the handler that keeps the ledger in step.

Two layers, as for the Asana receiver. The first runs over real HTTP: the stand-in Linear creates a webhook (with the secret we chose, there is no handshake) and then delivers signed bodies to the
receiver. The second is a simulator of seeded worlds of deliveries (genuine, tampered, stale, from the future, repeated, with a handler that fails some of the time) compared with a MODEL written
beside it that knows the rules and none of the code, and checks:

  * a delivery that is not signed correctly, or is outside the minute, never reaches the handler;
  * a delivery the handler finished is handled exactly once, however often its delivery id is sent again;
  * a delivery whose handler keeps failing is tried exactly five times, dead lettered, and answered 200 only at the fifth;
  * the audit chain verifies at the end and the secret is in no audit row.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import random
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.connectors.linear_fake import FakeLinear, KEY  # noqa: E402
from app.orchestration.errors import ApiError  # noqa: E402
from app.orchestration.ledger import Ledger  # noqa: E402
from app.orchestration.linear import LinearApiError, LinearClient  # noqa: E402
from app.orchestration.linear_webhook import LinearResolutionHandler, LinearWebhookReceiver, delivery_key  # noqa: E402
from app.orchestration.webhook import serve  # noqa: E402

#: Written out here on purpose: the rules are five tries and a minute (the saved page says "within a minute"), and a test that imported the constants would follow them wherever they were changed to.
MAX_ATTEMPTS = 5
WINDOW_MS = 60_000
SECRET = "d0c5bd7e1e5a4b7c9f2a6a3b8e1f4c7d"
NOW = 1_800_000_000.0  # seconds; the receiver's clock in these tests


def sig(body: bytes, secret: str = SECRET) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def payload(n: int = 1, *, stamp_ms: float | None = None, type_: str = "Issue", action: str = "update", ident: str | None = None) -> bytes:
    stamp = NOW * 1000 if stamp_ms is None else stamp_ms
    return json.dumps({"action": action, "type": type_, "data": {"id": ident or "i%d" % n}, "url": "u", "createdAt": "2026-12-01T10:00:00.000Z", "webhookTimestamp": stamp, "webhookId": "w"}).encode()


def hdrs(body: bytes, delivery: str | None = "d1", secret: str = SECRET) -> dict[str, str]:
    h = {"Linear-Signature": sig(body, secret), "Linear-Event": "Issue", "Content-Type": "application/json; charset=utf-8"}
    if delivery is not None:
        h["Linear-Delivery"] = delivery
    return h


def ready(handler=None, now: float = NOW):
    ledger = Ledger()
    seen: list[dict] = []
    receiver = LinearWebhookReceiver(ledger, handler or seen.append, clock=lambda: now)
    ledger.register_hook("h1")
    ledger.set_hook_secret("h1", SECRET)
    return ledger, receiver, seen


# ---------------------------------------------------------------- signature

def test_a_correctly_signed_fresh_delivery_reaches_the_handler_once_and_is_answered_200():
    ledger, receiver, seen = ready()
    body = payload()
    assert receiver.handle("h1", hdrs(body), body).status == 200
    assert len(seen) == 1 and seen[0]["type"] == "Issue" and ledger.verify_audit() == []


def test_the_signature_is_over_the_raw_bytes_not_a_reserialised_body():
    ledger, receiver, seen = ready()
    body = payload()
    spaced = json.dumps(json.loads(body), indent=2).encode()  # the same JSON, different bytes
    assert receiver.handle("h1", {"Linear-Signature": sig(body), "Linear-Delivery": "d1"}, spaced).status == 401
    assert receiver.handle("h1", {"Linear-Signature": sig(spaced), "Linear-Delivery": "d2"}, spaced).status == 200
    assert len(seen) == 1


@pytest.mark.parametrize("signature", [None, "", "   ", "zz" * 32, "0" * 64, "short"])
def test_no_signature_or_a_wrong_one_is_refused_and_nothing_is_read(signature):
    ledger, receiver, seen = ready()
    body = payload()
    h = {"Linear-Delivery": "d1"}
    if signature is not None:
        h["Linear-Signature"] = signature
    assert receiver.handle("h1", h, body).status == 401 and seen == []
    assert [r["action"] for r in ledger.audit_rows()] == ["refused_bad_signature"]


def test_a_signature_made_with_another_secret_is_refused():
    _, receiver, seen = ready()
    body = payload()
    assert receiver.handle("h1", hdrs(body, secret="another"), body).status == 401 and seen == []


def test_an_upper_case_hex_signature_is_still_hex_and_is_accepted():
    _, receiver, seen = ready()
    body = payload()
    h = hdrs(body)
    h["Linear-Signature"] = h["Linear-Signature"].upper()
    assert receiver.handle("h1", h, body).status == 200 and len(seen) == 1


def test_header_names_are_matched_without_regard_to_case():
    _, receiver, seen = ready()
    body = payload()
    assert receiver.handle("h1", {"linear-signature": sig(body), "LINEAR-DELIVERY": "d9"}, body).status == 200 and len(seen) == 1


def test_an_unknown_hook_a_retired_hook_a_hook_with_no_secret_and_a_huge_body():
    ledger, receiver, seen = ready()
    body = payload()
    assert receiver.handle("nope", hdrs(body), body).status == 404
    ledger.register_hook("h2")
    assert receiver.handle("h2", hdrs(body), body).status == 401
    ledger.retire_hook("h1")
    assert receiver.handle("h1", hdrs(body), body).status == 410
    ledger.register_hook("h3")
    ledger.set_hook_secret("h3", SECRET)
    big = b"x" * (1024 * 1024 + 1)
    assert receiver.handle("h3", hdrs(big), big).status == 413 and seen == []
    assert {"refused_unknown_hook", "refused_no_secret", "refused_too_large"} <= {r["action"] for r in ledger.audit_rows()}


# ---------------------------------------------------------------- the minute

@pytest.mark.parametrize("offset_ms, status", [(0, 200), (59_999, 200), (60_000, 200), (60_001, 401), (-59_999, 200), (-60_000, 200), (-60_001, 401), (3_600_000, 401), (-3_600_000, 401)])
def test_the_timestamp_window_is_a_minute_either_way_and_the_edge_is_inside(offset_ms, status):
    _, receiver, seen = ready()
    body = payload(stamp_ms=NOW * 1000 + offset_ms)
    assert receiver.handle("h1", hdrs(body), body).status == status
    assert len(seen) == (1 if status == 200 else 0)


def test_a_stale_delivery_is_checked_after_the_signature_so_the_reason_is_recorded_only_for_signed_ones():
    ledger, receiver, _ = ready()
    old = payload(stamp_ms=NOW * 1000 - 600_000)
    assert receiver.handle("h1", {"Linear-Signature": "0" * 64}, old).status == 401
    assert receiver.handle("h1", hdrs(old), old).status == 401
    assert [r["action"] for r in ledger.audit_rows()] == ["refused_bad_signature", "refused_stale"]


@pytest.mark.parametrize("stamp", ["1800000000000", None, True, [1], {"a": 1}])
def test_a_body_with_no_numeric_timestamp_is_malformed(stamp):
    ledger, receiver, seen = ready()
    raw = json.dumps({"action": "update", "type": "Issue", "data": {"id": "i1"}, "webhookTimestamp": stamp}).encode()
    assert receiver.handle("h1", hdrs(raw), raw).status == 400 and seen == []
    assert ledger.audit_rows()[-1]["action"] == "refused_malformed_body"


@pytest.mark.parametrize("raw", [b"not json", b"[1,2]", b'"text"', b"\xff\xfe", b"{}"])
def test_a_signed_body_that_is_not_an_event_object_is_malformed_not_a_crash(raw):
    _, receiver, seen = ready()
    assert receiver.handle("h1", hdrs(raw), raw).status == 400 and seen == []


# ---------------------------------------------------------------- one claim per delivery, retries, dead letter

def test_a_delivery_sent_again_with_the_same_id_is_answered_200_and_handled_once():
    ledger, receiver, seen = ready()
    body = payload()
    for _ in range(4):
        assert receiver.handle("h1", hdrs(body), body).status == 200
    assert len(seen) == 1 and [r["action"] for r in ledger.audit_rows()].count("duplicate_delivery") == 3


def test_a_delivery_with_no_id_is_keyed_by_its_body_and_two_different_bodies_are_two_deliveries():
    _, receiver, seen = ready()
    a, b = payload(1), payload(2)
    for body in (a, a, b):
        assert receiver.handle("h1", hdrs(body, delivery=None), body).status == 200
    assert len(seen) == 2
    assert delivery_key(None, a) == delivery_key("  ", a) != delivery_key(None, b) and delivery_key(" d1 ", a) == "linear:d1"


def test_a_failing_handler_is_answered_500_so_linear_retries_and_a_later_try_can_finish_it():
    calls: list[int] = []

    def flaky(event):
        calls.append(1)
        if len(calls) < 3:
            raise RuntimeError("the API was down")

    ledger, receiver, _ = ready(flaky)
    body = payload()
    assert [receiver.handle("h1", hdrs(body), body).status for _ in range(4)] == [500, 500, 200, 200]
    assert len(calls) == 3, "a finished delivery is not handled again"
    assert ledger.events("done") and ledger.events("failed") == []


def test_a_delivery_that_keeps_failing_is_tried_five_times_then_dead_lettered_and_answered_200_only_then():
    calls: list[int] = []

    def broken(event):
        calls.append(1)
        raise RuntimeError("never works")

    ledger, receiver, _ = ready(broken)
    body = payload()
    statuses = [receiver.handle("h1", hdrs(body), body).status for _ in range(8)]
    assert statuses[:MAX_ATTEMPTS] == [500] * (MAX_ATTEMPTS - 1) + [200], statuses
    assert len(calls) == MAX_ATTEMPTS and len(ledger.events("dead")) == 1
    assert statuses[MAX_ATTEMPTS:] == [200, 200, 200]
    assert "event_dead_lettered" in [r["action"] for r in ledger.audit_rows()]


def test_one_poisoned_delivery_does_not_block_its_neighbours():
    def handler(event):
        if event["data"]["id"] == "i1":
            raise RuntimeError("poison")

    ledger, receiver, _ = ready(handler)
    a, b = payload(1), payload(2)
    assert receiver.handle("h1", hdrs(a, "da"), a).status == 500
    assert receiver.handle("h1", hdrs(b, "db"), b).status == 200


def test_the_audit_chain_verifies_and_the_secret_is_in_no_row():
    ledger, receiver, _ = ready()
    for i in range(6):
        body = payload(i)
        receiver.handle("h1", hdrs(body, "d%d" % i), body)
        receiver.handle("h1", {"Linear-Signature": "0" * 64}, body)
    assert ledger.verify_audit() == []
    assert not any(SECRET in " ".join(str(v) for v in dict(r).values()) for r in ledger.audit_rows())


# ---------------------------------------------------------------- the handler that keeps the ledger in step

class StubClient:
    def __init__(self, state_type="completed", gone=False):
        self.state_type, self.gone, self.reads = state_type, gone, 0

    def get_issue(self, issue_id):
        self.reads += 1
        if self.gone:
            raise LinearApiError(200, ["Entity not found: Issue"], ["INPUT_ERROR"])
        return {"id": issue_id, "state": {"type": self.state_type}}


def ledger_with_ticket(ref="issue-1", state="open"):
    ledger = Ledger()
    ledger.lease_ticket("fp1", "linear", 30)
    ledger.ticket_created("fp1", ref)
    ledger.set_ticket_state("fp1", state)
    return ledger


def event(action="update", issue="issue-1", state_type="completed", type_="Issue", with_state=True):
    data: dict = {"id": issue}
    if with_state:
        data["state"] = {"id": "s", "name": "Done", "type": state_type}
    return {"action": action, "type": type_, "data": data}


@pytest.mark.parametrize("state_type, expected", [("completed", "closed"), ("canceled", "closed"), ("started", "open"), ("unstarted", "open"), ("backlog", "open"), ("triage", "open")])
def test_an_issue_update_marks_the_ledger_closed_or_open_by_the_state_type(state_type, expected):
    ledger = ledger_with_ticket(state="open" if expected == "closed" else "closed")
    LinearResolutionHandler(ledger, StubClient())(event(state_type=state_type))
    assert ledger.ticket("fp1")["state"] == expected


def test_closing_in_linear_is_recorded_and_then_reopening_in_linear_is_too():
    ledger = ledger_with_ticket()
    handler = LinearResolutionHandler(ledger, StubClient())
    handler(event(state_type="completed"))
    handler(event(state_type="started"))
    assert ledger.ticket("fp1")["state"] == "open"
    assert [r["action"] for r in ledger.audit_rows()] == ["ticket_closed_in_linear", "ticket_open_in_linear"]


def test_a_removed_issue_is_forgotten_so_the_next_failure_makes_a_new_one():
    ledger = ledger_with_ticket()
    LinearResolutionHandler(ledger, StubClient())(event(action="remove"))
    assert ledger.ticket("fp1") is None and ledger.audit_rows()[-1]["action"] == "ticket_deleted_in_linear"


def test_an_event_with_no_state_asks_linear_and_an_issue_that_vanished_is_forgotten():
    ledger = ledger_with_ticket()
    client = StubClient(state_type="completed")
    LinearResolutionHandler(ledger, client)(event(with_state=False))
    assert client.reads == 1 and ledger.ticket("fp1")["state"] == "closed"
    gone = ledger_with_ticket()
    LinearResolutionHandler(gone, StubClient(gone=True))(event(with_state=False))
    assert gone.ticket("fp1") is None


def test_a_failure_while_reading_the_issue_is_raised_so_the_receiver_counts_a_failed_try():
    class Broken:
        def get_issue(self, issue_id):
            raise ApiError(500, ["down"], retryable=True)

    with pytest.raises(ApiError):
        LinearResolutionHandler(ledger_with_ticket(), Broken())(event(with_state=False))


@pytest.mark.parametrize("ev", [event(issue="other"), event(type_="Comment"), event(type_="IssueLabel"), event(action="create"), {"type": "Issue"}, {}])
def test_events_for_other_issues_other_types_and_other_actions_are_ignored(ev):
    ledger = ledger_with_ticket()
    client = StubClient()
    LinearResolutionHandler(ledger, client)(ev)
    assert ledger.ticket("fp1")["state"] == "open" and client.reads == 0 and ledger.audit_rows() == []


# ---------------------------------------------------------------- over real HTTP, with the stand-in creating the webhook

def test_over_real_http_the_stand_in_creates_a_webhook_and_delivers_signed_events_that_close_and_reopen_the_ledger_ticket():
    ledger = Ledger()
    receiver = LinearWebhookReceiver(ledger, LinearResolutionHandler(ledger, None))
    ledger.register_hook("h1")
    ledger.set_hook_secret("h1", SECRET)
    server = serve(receiver, "127.0.0.1", 0, prefix="linear")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        port = server.server_address[1]
        with FakeLinear() as fake:
            client = LinearClient(KEY, fake.url + "/graphql", sleep=lambda s: None)
            hook = client.create_webhook("http://127.0.0.1:%d/hooks/linear/h1" % port, "team-1", SECRET)
            issue = client.create_issue("team-1", "[fp-x] boom", "x")
            ledger.lease_ticket("fp1", "linear", 30)
            ledger.ticket_created("fp1", issue["id"])
            fake.human_sets_state(issue["id"], "Done")
            assert fake.deliver(hook, fake.issue_event(issue["id"]), delivery_id="a1") == 200
            assert ledger.ticket("fp1")["state"] == "closed"
            fake.human_sets_state(issue["id"], "Todo")
            assert fake.deliver(hook, fake.issue_event(issue["id"]), delivery_id="a2") == 200
            assert ledger.ticket("fp1")["state"] == "open"
            assert fake.deliver(hook, fake.issue_event(issue["id"]), delivery_id="a2") == 200, "a repeat of a handled delivery"
            assert fake.deliver(hook, fake.issue_event(issue["id"]), delivery_id="a3", signature="0" * 64) == 401
            assert fake.deliver(hook, fake.issue_event(issue["id"]), delivery_id="a4", timestamp_ms=int(NOW * 1000)) == 401, "a body a long time old"
            assert fake.deliver(hook, fake.issue_event(issue["id"], "remove"), delivery_id="a5") == 200
            assert ledger.ticket("fp1") is None
        assert ledger.verify_audit() == []
        assert len(ledger.events("done")) == 3
    finally:
        server.shutdown()
        server.server_close()


def test_over_real_http_an_unknown_path_is_a_404_and_the_wrong_prefix_is_too():
    import urllib.error
    import urllib.request

    ledger = Ledger()
    server = serve(LinearWebhookReceiver(ledger, lambda e: None), "127.0.0.1", 0, prefix="linear")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        port = server.server_address[1]
        for path in ("/hooks/asana/h1", "/hooks/linear", "/x"):
            with pytest.raises(urllib.error.HTTPError) as err:
                urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:%d%s" % (port, path), data=b"{}", method="POST"), timeout=5)
            assert err.value.code == 404
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------- seeded worlds against a model

class Model:
    """The rules, written without looking at the receiver: what each delivery should be answered, and what the handler should have seen."""

    def __init__(self):
        self.state: dict[str, tuple[str, int]] = {}  # delivery id -> (status, attempts)

    def expect(self, delivery: str, signed: bool, skew_ms: float, handler_ok: bool) -> tuple[int, bool]:
        if not signed:
            return 401, False
        if abs(skew_ms) > WINDOW_MS:
            return 401, False
        status, attempts = self.state.get(delivery, ("new", 0))
        if status in ("done", "dead"):
            return 200, False
        attempts += 1
        if handler_ok:
            self.state[delivery] = ("done", attempts)
            return 200, True
        if attempts >= MAX_ATTEMPTS:
            self.state[delivery] = ("dead", attempts)
            return 200, True
        self.state[delivery] = ("failed", attempts)
        return 500, True


@pytest.mark.parametrize("seed", range(150))
def test_seeded_worlds_agree_with_the_model_on_every_answer_and_every_handler_call(seed):
    rng = random.Random(seed)
    ledger = Ledger()
    calls: list[str] = []
    plan: dict[str, bool] = {}

    def handler(ev):
        d = ev["data"]["id"]
        calls.append(d)
        if not plan.get(d, True):
            raise RuntimeError("scripted failure")

    receiver = LinearWebhookReceiver(ledger, handler, clock=lambda: NOW)
    ledger.register_hook("h1")
    ledger.set_hook_secret("h1", SECRET)
    model = Model()
    expected_calls: list[str] = []
    ids = ["x%d" % i for i in range(rng.randint(2, 6))]
    for d in ids:
        plan[d] = rng.random() > 0.3
    for _ in range(rng.randint(15, 60)):
        d = rng.choice(ids)
        skew = rng.choice([0, 0, 0, 1_000, 59_000, -59_000, 60_000, 60_001, -60_001, 500_000])
        signed = rng.random() > 0.2
        if rng.random() < 0.1:
            plan[d] = True  # the cause of a failure is fixed
        body = payload(0, stamp_ms=NOW * 1000 + skew, ident=d)
        # the claim key is the delivery id, so the body's id field is what the handler sees and the delivery header is the same name
        h = hdrs(body, d) if signed else {"Linear-Signature": "f" * 64, "Linear-Delivery": d}
        want, handled = model.expect(d, signed, skew, plan[d])
        got = receiver.handle("h1", h, body).status
        assert got == want, (seed, d, skew, signed)
        if handled:
            expected_calls.append(d)
    assert calls == expected_calls
    assert ledger.verify_audit() == []
    assert not any(SECRET in " ".join(str(v) for v in dict(r).values()) for r in ledger.audit_rows())
    attempts = {r["event_key"]: r["attempts"] for r in ledger.events("dead")}
    assert all(a == MAX_ATTEMPTS for a in attempts.values())
