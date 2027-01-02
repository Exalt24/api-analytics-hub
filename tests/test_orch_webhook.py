"""The Asana webhook receiver: handshake, signature, one claim per event, dead letter, audit trail.

Two layers. The first runs the whole thing over real HTTP: the stand-in Asana creates a webhook against the receiver (the handshake happens inside that call, as on the saved create
webhook page) and then delivers signed bodies. The second is a simulator that plays seeded worlds of deliveries (genuine, tampered, repeated, reordered, empty, with a handler that
fails some of the time) and checks the rules as invariants:

  * a delivery that is not signed correctly never reaches the handler;
  * an event the handler finished is handled exactly once, however often it is redelivered;
  * an event whose handler keeps failing is tried exactly MAX_ATTEMPTS times, dead lettered, and never tried again;
  * the audit chain verifies at the end and has one row at least per delivery.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import random
import sqlite3
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.connectors.asana_fake import FakeAsana, TOKEN  # noqa: E402
from app.orchestration.asana import AsanaClient  # noqa: E402
from app.orchestration.ledger import GENESIS, Ledger  # noqa: E402

#: Written out here on purpose: the rule is five tries (docs/orchestration.md), and a test that imported the constant would follow it wherever it was changed to.
MAX_ATTEMPTS = 5
from app.orchestration.webhook import AsanaWebhookReceiver, event_key, serve, sign  # noqa: E402

SECRET = "b537207f20cbfa02357cf448134da559e8bd39d61597dcd5631b8012eae53e81"


def body_of(*events) -> bytes:
    return json.dumps({"events": list(events)}).encode("utf-8")


def ev(n: int, action: str = "changed") -> dict:
    return {"action": action, "created_at": "2026-12-01T00:00:%02dZ" % (n % 60), "resource": {"gid": str(1000 + n), "resource_type": "task"}, "user": {"gid": "1"}}


def ready(handler=None):
    ledger = Ledger()
    seen: list[dict] = []
    receiver = AsanaWebhookReceiver(ledger, handler or seen.append)
    ledger.register_hook("h1")
    assert receiver.handle("h1", {"X-Hook-Secret": SECRET}, b"{}").status == 200
    return ledger, receiver, seen


# ---------------------------------------------------------------- handshake

def test_the_handshake_echoes_the_secret_and_stores_it_for_a_registered_hook():
    ledger = Ledger()
    receiver = AsanaWebhookReceiver(ledger, lambda e: None)
    ledger.register_hook("h1")
    reply = receiver.handle("h1", {"x-hook-secret": SECRET}, b"{}")
    assert reply.status == 200 and reply.headers == {"X-Hook-Secret": SECRET}
    assert ledger.hook("h1")["secret"] == SECRET and ledger.hook("h1")["state"] == "established"


def test_a_handshake_for_an_unknown_hook_is_refused_and_plants_nothing():
    ledger = Ledger()
    receiver = AsanaWebhookReceiver(ledger, lambda e: None)
    assert receiver.handle("nope", {"X-Hook-Secret": SECRET}, b"{}").status == 404
    assert ledger.hook("nope") is None


def test_a_second_handshake_with_another_secret_cannot_replace_the_first():
    ledger, receiver, _ = ready()
    reply = receiver.handle("h1", {"X-Hook-Secret": "attacker"}, b"{}")
    assert reply.status == 403 and "X-Hook-Secret" not in reply.headers
    assert ledger.hook("h1")["secret"] == SECRET


def test_the_same_handshake_repeated_is_answered_the_same_way():
    ledger, receiver, _ = ready()
    reply = receiver.handle("h1", {"X-Hook-Secret": SECRET}, b"{}")
    assert reply.status == 200 and reply.headers["X-Hook-Secret"] == SECRET


def test_an_empty_handshake_secret_is_refused():
    ledger = Ledger()
    receiver = AsanaWebhookReceiver(ledger, lambda e: None)
    ledger.register_hook("h1")
    assert receiver.handle("h1", {"X-Hook-Secret": ""}, b"{}").status == 400
    assert ledger.hook("h1")["secret"] is None


def test_a_delivery_before_the_handshake_is_refused():
    ledger = Ledger()
    called: list = []
    receiver = AsanaWebhookReceiver(ledger, called.append)
    ledger.register_hook("h1")
    raw = body_of(ev(1))
    assert receiver.handle("h1", {"X-Hook-Signature": sign(SECRET, raw)}, raw).status == 401
    assert called == []


# ---------------------------------------------------------------- signature

def test_a_correctly_signed_delivery_is_handled_and_answered_200():
    ledger, receiver, seen = ready()
    raw = body_of(ev(1), ev(2))
    assert receiver.handle("h1", {"X-Hook-Signature": sign(SECRET, raw)}, raw).status == 200
    assert [e["resource"]["gid"] for e in seen] == ["1001", "1002"]


@pytest.mark.parametrize("how", ["missing", "wrong", "other_secret", "body_changed", "uppercase_is_not_equal_but_hex_is_hex"])
def test_a_delivery_that_is_not_signed_correctly_is_refused_and_never_reaches_the_handler(how):
    ledger, receiver, seen = ready()
    raw = body_of(ev(1))
    headers = {
        "missing": {},
        "wrong": {"X-Hook-Signature": "0" * 64},
        "other_secret": {"X-Hook-Signature": sign("not the secret", raw)},
        "body_changed": {"X-Hook-Signature": sign(SECRET, body_of(ev(2)))},
        "uppercase_is_not_equal_but_hex_is_hex": {"X-Hook-Signature": sign(SECRET, raw).upper()},
    }[how]
    assert receiver.handle("h1", headers, raw).status == 401
    assert seen == [] and ledger.events() == []


def test_the_signature_is_computed_over_the_raw_bytes_not_over_a_reserialised_body():
    ledger, receiver, seen = ready()
    raw = b'{ "events" : [ {"action":"changed", "resource":{"gid":"1","resource_type":"task"}} ] }'
    assert receiver.handle("h1", {"X-Hook-Signature": sign(SECRET, raw)}, raw).status == 200
    reserialised = json.dumps(json.loads(raw)).encode()
    assert reserialised != raw
    assert receiver.handle("h1", {"X-Hook-Signature": sign(SECRET, raw)}, reserialised).status == 401


def test_the_signature_is_a_sha256_hmac_as_the_saved_page_says():
    raw = body_of(ev(1))
    assert sign(SECRET, raw) == hmac.new(SECRET.encode(), raw, hashlib.sha256).hexdigest()


def test_a_signed_but_malformed_body_is_a_400_and_nothing_is_claimed():
    ledger, receiver, seen = ready()
    for raw in (b"not json", b'{"events": "x"}', b'{"events": [1]}', b"{}", b"\xff\xfe"):
        assert receiver.handle("h1", {"X-Hook-Signature": sign(SECRET, raw)}, raw).status == 400
    assert seen == [] and ledger.events() == []


def test_a_body_over_the_cap_is_refused_before_it_is_read():
    ledger, receiver, seen = ready()
    raw = b"x" * (1024 * 1024 + 1)
    assert receiver.handle("h1", {"X-Hook-Signature": sign(SECRET, raw)}, raw).status == 413


def test_a_retired_hook_is_answered_410_so_asana_deletes_it():
    ledger, receiver, seen = ready()
    ledger.retire_hook("h1")
    raw = body_of(ev(1))
    assert receiver.handle("h1", {"X-Hook-Signature": sign(SECRET, raw)}, raw).status == 410


def test_a_heartbeat_with_no_events_is_answered_200_and_audited():
    ledger, receiver, seen = ready()
    raw = body_of()
    assert receiver.handle("h1", {"X-Hook-Signature": sign(SECRET, raw)}, raw).status == 200
    assert "heartbeat" in [r["action"] for r in ledger.audit_rows()] and seen == []


# ---------------------------------------------------------------- claims, retries, dead letters

def test_a_redelivered_event_is_answered_200_and_handled_once():
    ledger, receiver, seen = ready()
    raw = body_of(ev(1))
    for _ in range(3):
        assert receiver.handle("h1", {"X-Hook-Signature": sign(SECRET, raw)}, raw).status == 200
    assert len(seen) == 1


def test_the_same_event_inside_a_bigger_delivery_is_still_handled_once():
    ledger, receiver, seen = ready()
    a = body_of(ev(1))
    b = body_of(ev(1), ev(2))
    receiver.handle("h1", {"X-Hook-Signature": sign(SECRET, a)}, a)
    receiver.handle("h1", {"X-Hook-Signature": sign(SECRET, b)}, b)
    assert [e["resource"]["gid"] for e in seen] == ["1001", "1002"]


def test_a_failing_handler_is_answered_500_so_asana_resends_and_dead_lettered_after_five_tries():
    calls: list = []

    def broken(event):
        calls.append(event)
        raise RuntimeError("downstream is down")

    ledger, receiver, _ = ready(broken)
    raw = body_of(ev(1))
    statuses = [receiver.handle("h1", {"X-Hook-Signature": sign(SECRET, raw)}, raw).status for _ in range(MAX_ATTEMPTS + 3)]
    assert statuses[:MAX_ATTEMPTS - 1] == [500] * (MAX_ATTEMPTS - 1)
    assert statuses[MAX_ATTEMPTS - 1:] == [200] * 4, "after the dead letter Asana must be told to stop resending"
    assert len(calls) == MAX_ATTEMPTS
    dead = ledger.events("dead")
    assert len(dead) == 1 and "downstream is down" in dead[0]["last_error"]
    assert "event_dead_lettered" in [r["action"] for r in ledger.audit_rows()]


def test_a_dead_letter_can_be_replayed_by_a_person_and_gets_its_tries_again():
    state = {"fail": True}
    calls: list = []

    def flaky(event):
        calls.append(event)
        if state["fail"]:
            raise RuntimeError("down")

    ledger, receiver, _ = ready(flaky)
    raw = body_of(ev(1))
    for _ in range(MAX_ATTEMPTS):
        receiver.handle("h1", {"X-Hook-Signature": sign(SECRET, raw)}, raw)
    key = event_key(ev(1))
    assert ledger.events("dead")[0]["event_key"] == key
    state["fail"] = False
    assert ledger.requeue_dead(key) is True and ledger.requeue_dead(key) is False
    assert receiver.handle("h1", {"X-Hook-Signature": sign(SECRET, raw)}, raw).status == 200
    assert ledger.events("done")[0]["event_key"] == key


def test_one_failing_event_does_not_stop_its_neighbours_in_the_same_delivery():
    handled: list = []

    def handler(event):
        if event["resource"]["gid"] == "1002":
            raise RuntimeError("bad one")
        handled.append(event["resource"]["gid"])

    ledger, receiver, _ = ready(handler)
    raw = body_of(ev(1), ev(2), ev(3))
    assert receiver.handle("h1", {"X-Hook-Signature": sign(SECRET, raw)}, raw).status == 500
    assert handled == ["1001", "1003"]


def test_two_deliveries_of_one_event_at_the_same_moment_run_the_handler_once():
    entered = threading.Event()
    release = threading.Event()
    calls: list = []

    def slow(event):
        calls.append(event)
        entered.set()
        release.wait(5)

    ledger, receiver, _ = ready(slow)
    raw = body_of(ev(1))
    results: list[int] = []
    first = threading.Thread(target=lambda: results.append(receiver.handle("h1", {"X-Hook-Signature": sign(SECRET, raw)}, raw).status))
    first.start()
    assert entered.wait(5)
    results.append(receiver.handle("h1", {"X-Hook-Signature": sign(SECRET, raw)}, raw).status)
    release.set()
    first.join(5)
    # the copy that arrived while the first was still running is not told it was handled: that run may still fail
    assert len(calls) == 1 and sorted(results) == [200, 500]


def test_an_event_whose_worker_died_is_taken_over_when_its_lease_runs_out():
    clock = {"t": 1000.0}
    ledger = Ledger(clock=lambda: clock["t"])
    assert ledger.claim_event("k", "h", "{}") == "new"
    assert ledger.claim_event("k", "h", "{}") == "running"
    clock["t"] += 31
    assert ledger.claim_event("k", "h", "{}") == "retry"


# ---------------------------------------------------------------- the audit trail

def test_the_audit_trail_cannot_be_updated_or_deleted_and_a_tamper_is_found():
    ledger, receiver, _ = ready()
    raw = body_of(ev(1))
    receiver.handle("h1", {"X-Hook-Signature": sign(SECRET, raw)}, raw)
    assert ledger.verify_audit() == []
    with pytest.raises(sqlite3.DatabaseError):
        ledger._db.execute("update audit set detail = 'x' where id = 1")
    with pytest.raises(sqlite3.DatabaseError):
        ledger._db.execute("delete from audit where id = 1")
    # a person with the file can drop the triggers and edit: the chain must show it
    ledger._db.execute("drop trigger audit_no_update")
    ledger._db.execute("update audit set detail = 'tampered' where id = 2")
    assert any("edited" in p for p in ledger.verify_audit())


def test_removing_or_reordering_audit_rows_is_found():
    ledger, receiver, _ = ready()
    for n in (1, 2):
        raw = body_of(ev(n))
        receiver.handle("h1", {"X-Hook-Signature": sign(SECRET, raw)}, raw)
    n = len(ledger.audit_rows())
    assert n >= 3
    ledger._db.execute("drop trigger audit_no_delete")
    ledger._db.execute("delete from audit where id = 2")
    problems = ledger.verify_audit()
    assert any("missing" in p for p in problems) and any("does not link" in p for p in problems)


def test_the_first_row_links_to_the_genesis_hash_and_a_secret_is_never_written_to_the_trail():
    ledger, receiver, _ = ready()
    assert ledger.audit_rows()[0]["prev_hash"] == GENESIS
    assert all(SECRET not in str(tuple(r)) for r in ledger.audit_rows())


# ---------------------------------------------------------------- over real HTTP with the stand-in Asana

def test_the_stand_in_asana_creates_a_webhook_through_the_real_http_handshake_and_delivers_signed_events():
    ledger = Ledger()
    seen: list = []
    receiver = AsanaWebhookReceiver(ledger, seen.append)
    ledger.register_hook("tok123")
    server = serve(receiver, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        port = server.server_address[1]
        with FakeAsana() as asana:
            project = asana.add_project("P1")
            client = AsanaClient(TOKEN, asana.url)
            hook = client.create_webhook(project, "http://127.0.0.1:%d/hooks/asana/tok123" % port)
            assert asana.handshakes[-1]["ok"] is True
            assert ledger.hook("tok123")["secret"] == asana.webhooks[hook["gid"]]["secret"]
            assert asana.deliver(hook["gid"], [ev(1), ev(2)]) == 200
            assert asana.deliver(hook["gid"], [ev(1)]) == 200  # redelivered
            assert asana.deliver(hook["gid"], [ev(3)], signature="0" * 64) == 401
            assert asana.deliver(hook["gid"], [ev(4)], secret="wrong") == 401
            assert len(seen) == 2
            assert ledger.verify_audit() == []
    finally:
        server.shutdown()
        server.server_close()


def test_the_handshake_fails_when_the_receiver_does_not_know_the_hook_and_asana_does_not_create_it():
    ledger = Ledger()
    receiver = AsanaWebhookReceiver(ledger, lambda e: None)
    server = serve(receiver, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with FakeAsana() as asana:
            project = asana.add_project("P1")
            client = AsanaClient(TOKEN, asana.url)
            from app.orchestration.errors import ApiError
            with pytest.raises(ApiError):
                client.create_webhook(project, "http://127.0.0.1:%d/hooks/asana/unregistered" % server.server_address[1])
            assert asana.webhooks == {}
    finally:
        server.shutdown()
        server.server_close()


def test_a_wrong_path_is_a_404():
    ledger = Ledger()
    server = serve(AsanaWebhookReceiver(ledger, lambda e: None), "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        import urllib.error
        import urllib.request
        req = urllib.request.Request("http://127.0.0.1:%d/elsewhere" % server.server_address[1], data=b"{}", method="POST")
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(req, timeout=5)
        assert err.value.code == 404
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------- seeded worlds

def play(seed: int) -> None:
    """One world. The oracle is a plain model written beside the receiver: per event, how many times the handler ran, whether it is done or dead, and the status each delivery must get."""
    rng = random.Random(seed)
    ledger = Ledger()
    ledger.register_hook("h1")
    calls: dict[str, int] = {}
    failing_calls: dict[str, int] = {}  # the first n calls of an event fail; a very large n fails for ever

    def handler(event):
        gid = event["resource"]["gid"] + event["action"]
        calls[gid] = calls.get(gid, 0) + 1
        if calls[gid] <= failing_calls.get(gid, 0):
            raise RuntimeError("fails on call %d" % calls[gid])

    receiver = AsanaWebhookReceiver(ledger, handler)
    assert receiver.handle("h1", {"X-Hook-Secret": SECRET}, b"{}").status == 200
    events = [ev(n, rng.choice(["changed", "added", "deleted"])) for n in range(rng.randint(2, 8))]
    gids = [e["resource"]["gid"] + e["action"] for e in events]
    for gid in gids:
        roll = rng.random()
        failing_calls[gid] = 10 ** 6 if roll < 0.2 else (rng.randint(1, MAX_ATTEMPTS + 2) if roll < 0.5 else 0)
    model_calls = {g: 0 for g in gids}
    model_state = {g: "fresh" for g in gids}  # fresh | failed | done | dead
    model_attempts = {g: 0 for g in gids}
    deliveries = rng.randint(5, 40)
    for _ in range(deliveries):
        batch = rng.sample(events, rng.randint(0, min(3, len(events))))
        raw = body_of(*batch)
        kind = rng.choice(["good", "good", "good", "tampered", "unsigned", "wrong_secret"])
        headers = {"good": {"X-Hook-Signature": sign(SECRET, raw)}, "tampered": {"X-Hook-Signature": sign(SECRET, raw + b" ")},
                   "unsigned": {}, "wrong_secret": {"X-Hook-Signature": sign("x", raw)}}[kind]
        status = receiver.handle("h1", headers, raw).status
        if kind != "good":
            assert status == 401
            continue
        expect = 200
        for e in batch:
            g = e["resource"]["gid"] + e["action"]
            if model_state[g] in ("done", "dead"):
                continue
            model_calls[g] += 1
            if model_calls[g] <= failing_calls[g]:
                model_attempts[g] += 1
                model_state[g] = "dead" if model_attempts[g] >= MAX_ATTEMPTS else "failed"
                if model_state[g] == "failed":
                    expect = 500
            else:
                model_state[g] = "done"
        assert status == expect
        assert calls == {g: n for g, n in model_calls.items() if n}, "the handler ran a different number of times than the rules allow"
    for e in events:
        g = e["resource"]["gid"] + e["action"]
        rows = [r for r in ledger.events() if r["event_key"] == event_key(e)]
        if model_state[g] == "fresh":
            assert rows == []
        else:
            assert rows[0]["status"] == model_state[g], (g, rows[0]["status"], model_state[g])
        if model_state[g] == "dead":
            assert calls[g] == MAX_ATTEMPTS
    assert ledger.verify_audit() == []
    assert len(ledger.audit_rows()) >= deliveries + 1


@pytest.mark.parametrize("seed", range(150))
def test_seeded_worlds_of_deliveries_keep_every_rule(seed):
    play(seed)
