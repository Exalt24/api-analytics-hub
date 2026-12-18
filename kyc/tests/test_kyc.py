"""Tests for the Sumsub style KYC connector. Every refusal has a positive control beside it."""
import json
import random
import threading

import pytest

from sumsub_standin import StandIn, deliver, deliver_with_resends, webhook_request
from receiver_server import serve_in_thread
from sumsubkit import Receiver, Store, SumsubClient, SumsubError, TransportError
from sumsubkit.signing import digest_matches, payload_digest, request_signature
from sumsubkit.webhook import review_state

SECRET = "webhook-secret"


class Clock:
    def __init__(self, now=1_700_000_000.0):
        self.now = now

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def standin(clock):
    s = StandIn(clock=clock).start()
    yield s
    s.stop()


@pytest.fixture
def client(standin, clock):
    return SumsubClient(standin.url, "tok", "shh", clock=clock, sleep=clock.sleep)


def event(kind="applicantReviewed", applicant="a" * 24, created="2026-12-18 08:00:00.000", answer=None,
          reject=None, status="completed", **extra):
    doc = {"applicantId": applicant, "externalUserId": "u-1", "type": kind, "correlationId": "c-" + created,
           "createdAtMs": created, "reviewStatus": status, "sandboxMode": False}
    if answer:
        doc["reviewResult"] = {"reviewAnswer": answer, "reviewRejectType": reject}
    doc.update(extra)
    return doc


def send(receiver, payload, secret=SECRET, alg="HMAC_SHA256_HEX"):
    headers, raw = webhook_request(payload, secret, alg)
    return receiver.handle(headers, raw)


@pytest.fixture
def receiver():
    return Receiver(Store(), SECRET)


# ---------------------------------------------------------------- signing

def test_request_signature_matches_the_vendors_worked_string():
    body = b'{"ttlInSecs": 600, "userId": "johndoeID", "levelName": "basic-kyc-level"}'
    import hashlib
    import hmac
    by_hand = hmac.new(b"key", b"1607551635POST/resources/accessTokens/sdk" + body, hashlib.sha256).hexdigest()
    assert request_signature("key", 1607551635, "post", "/resources/accessTokens/sdk", body) == by_hand


def test_signature_covers_method_query_and_every_body_byte():
    base = request_signature("k", 10, "POST", "/p?levelName=a", b"{}")
    assert request_signature("k", 10, "POST", "/p?levelName=a", b"{}") == base
    assert request_signature("k", 10, "GET", "/p?levelName=a", b"{}") != base
    assert request_signature("k", 10, "POST", "/p?levelName=b", b"{}") != base
    assert request_signature("k", 10, "POST", "/p?levelName=a", b"{ }") != base
    assert request_signature("k", 11, "POST", "/p?levelName=a", b"{}") != base
    assert request_signature("k", 10, "POST", "/p?levelName=a", b"{}") == base.lower()


def test_digest_algorithms_and_refusals():
    raw = b'{"a":1}'
    for alg in ("HMAC_SHA256_HEX", "HMAC_SHA512_HEX"):
        assert digest_matches("s", raw, payload_digest("s", raw, alg), alg)
    sha1 = payload_digest("s", raw, "HMAC_SHA1_HEX")
    assert not digest_matches("s", raw, sha1, "HMAC_SHA1_HEX")
    assert digest_matches("s", raw, sha1, "HMAC_SHA1_HEX", allow_sha1=True)
    good = payload_digest("s", raw, "HMAC_SHA256_HEX")
    assert not digest_matches("s", raw, good, "HMAC_MD5_HEX")
    assert not digest_matches("s", raw, good, None)
    assert not digest_matches("s", raw, None, "HMAC_SHA256_HEX")
    assert not digest_matches("s", raw + b" ", good, "HMAC_SHA256_HEX")
    assert not digest_matches("other", raw, good, "HMAC_SHA256_HEX")
    assert not digest_matches("s", raw, good, "HMAC_SHA512_HEX")


# ---------------------------------------------------------------- client against the stand-in

def test_create_applicant_sends_signed_request_and_reads_status(client, standin):
    applicant, created = client.create_applicant("user-1", "basic-kyc-level", email="a@b.example", country="GBR")
    assert created and len(applicant["id"]) == 24 and applicant["externalUserId"] == "user-1"
    assert applicant["review"]["levelName"] == "basic-kyc-level"
    review = client.get_review(applicant["id"])
    assert (review.status, review.answer) == ("init", None)
    standin.set_review(applicant["id"], "completed", "RED", "RETRY", ["BAD_PROOF_OF_IDENTITY"])
    review = client.get_review(applicant["id"])
    assert (review.status, review.answer, review.reject_type, review.labels) == (
        "completed", "RED", "RETRY", ("BAD_PROOF_OF_IDENTITY",))


def test_a_wrong_secret_is_refused_and_not_retried(standin, clock):
    bad = SumsubClient(standin.url, "tok", "wrong", clock=clock, sleep=clock.sleep)
    with pytest.raises(SumsubError) as e:
        bad.create_applicant("user-1", "lvl")
    assert e.value.status == 401 and bad.calls == 1 and standin.requests == 1


def test_a_clock_more_than_a_minute_off_is_refused(standin, clock):
    skewed = SumsubClient(standin.url, "tok", "shh", clock=lambda: clock() + 120, sleep=clock.sleep)
    with pytest.raises(SumsubError) as e:
        skewed.create_applicant("user-1", "lvl")
    assert e.value.status == 401
    ok = SumsubClient(standin.url, "tok", "shh", clock=lambda: clock() + 30, sleep=clock.sleep)
    assert ok.create_applicant("user-1", "lvl")[1]


@pytest.mark.parametrize("fault", [500, 502, 429])
def test_transient_answers_are_retried_then_succeed(client, standin, fault):
    standin.faults += [("status", fault), ("status", fault)]
    applicant, created = client.create_applicant("user-2", "lvl")
    assert created and client.calls == 3
    assert len(standin.applicants) == 1


@pytest.mark.parametrize("fault", [400, 403, 404])
def test_other_client_errors_are_not_retried(client, standin, fault):
    standin.faults.append(("status", fault))
    with pytest.raises(SumsubError) as e:
        client.create_applicant("user-3", "lvl")
    assert e.value.status == fault and client.calls == 1


def test_retries_give_up_after_the_attempt_budget(client, standin):
    standin.faults += [("status", 500)] * 10
    with pytest.raises(SumsubError) as e:
        client.create_applicant("user-4", "lvl")
    assert e.value.status == 500 and client.calls == 4 and not standin.applicants


def test_every_attempt_is_signed_with_its_own_timestamp(standin, clock):
    # the waits add up to more than a minute: a signature reused from the first attempt would be refused
    slow = SumsubClient(standin.url, "tok", "shh", clock=clock, sleep=lambda s: clock.sleep(s), backoff=40.0)
    standin.faults += [("status", 500), ("status", 500)]
    applicant, created = slow.create_applicant("user-5", "lvl")
    assert created
    assert len(set(standin.seen_ts)) == len(standin.seen_ts) == 1  # only the signed, accepted call is checked
    assert standin.seen_ts[0] - 1_700_000_000 >= 40 + 80


def test_transport_errors_are_retried(standin, clock):
    calls = {"n": 0}
    from sumsubkit.client import urllib_transport

    def flaky(method, url, headers, body, timeout):
        calls["n"] += 1
        if calls["n"] < 3:
            raise TransportError("connection reset")
        return urllib_transport(method, url, headers, body, timeout)

    c = SumsubClient(standin.url, "tok", "shh", transport=flaky, clock=clock, sleep=clock.sleep)
    assert c.create_applicant("user-6", "lvl")[1] and calls["n"] == 3


def test_transport_errors_surface_when_the_budget_runs_out(standin, clock):
    def dead(*a):
        raise TransportError("timed out")

    c = SumsubClient(standin.url, "tok", "shh", transport=dead, clock=clock, sleep=clock.sleep, attempts=3)
    with pytest.raises(TransportError):
        c.create_applicant("user-7", "lvl")


def test_a_lost_answer_is_resolved_by_lookup_not_a_second_applicant(client, standin):
    standin.faults.append(("drop_after_create",))
    applicant, created = client.create_applicant("user-8", "lvl")
    assert len(standin.applicants) == 1
    assert applicant["id"] in standin.applicants and created is False
    again, created_again = client.create_applicant("user-8", "lvl")
    assert again["id"] == applicant["id"] and created_again is False and len(standin.applicants) == 1


def test_a_missing_applicant_is_an_error_not_an_empty_answer(client):
    with pytest.raises(SumsubError) as e:
        client.get_applicant_by_external_id("nobody")
    assert e.value.status == 404


@pytest.mark.parametrize("bad", ["", "a/b", "a b", "x" * 65, "a?b=1", "../../x"])
def test_ids_that_could_change_the_route_are_refused_before_any_call(client, standin, bad):
    for call in (lambda: client.get_review(bad), lambda: client.create_applicant(bad, "lvl"),
                 lambda: client.get_applicant_by_external_id(bad)):
        with pytest.raises(ValueError):
            call()
    assert standin.requests == 0


def test_level_name_is_quoted_into_the_query(client, standin):
    applicant, _ = client.create_applicant("user-9", "basic kyc&x=1")
    assert applicant["review"]["levelName"] == "basic%20kyc%26x%3D1"
    assert len(standin.applicants) == 1


# ---------------------------------------------------------------- webhook receiver

def test_valid_signature_is_accepted_and_applied(receiver):
    assert send(receiver, event(answer="GREEN")) == (200, "applied")
    assert receiver.store.get("a" * 24)["status"] == "approved"


@pytest.mark.parametrize("alg", ["HMAC_SHA256_HEX", "HMAC_SHA512_HEX"])
def test_both_current_algorithms_work(receiver, alg):
    assert send(receiver, event(answer="GREEN"), alg=alg)[0] == 200


def test_sha1_is_refused_unless_enabled():
    strict = Receiver(Store(), SECRET)
    assert send(strict, event(answer="GREEN"), alg="HMAC_SHA1_HEX")[0] == 401
    lenient = Receiver(Store(), SECRET, allow_sha1=True)
    assert send(lenient, event(answer="GREEN"), alg="HMAC_SHA1_HEX")[0] == 200


def test_bad_signature_answers_401_and_changes_nothing(receiver):
    assert send(receiver, event(answer="GREEN"), secret="forged")[0] == 401
    headers, raw = webhook_request(event(answer="GREEN"), SECRET)
    assert receiver.handle(headers, raw.replace(b"GREEN", b"RED  "))[0] == 401
    headers.pop("X-Payload-Digest")
    assert receiver.handle(headers, raw)[0] == 401
    assert receiver.store.get("a" * 24) is None and receiver.store.deliveries() == []
    assert receiver.handle(*webhook_request(event(answer="GREEN"), SECRET))[0] == 200


def test_header_names_are_case_insensitive(receiver):
    headers, raw = webhook_request(event(answer="GREEN"), SECRET)
    lowered = {k.lower(): v for k, v in headers.items()}
    assert receiver.handle(lowered, raw)[0] == 200


@pytest.mark.parametrize("answer,reject,state", [("GREEN", None, "approved"), ("RED", "FINAL", "rejected"),
                                                  ("RED", "RETRY", "resubmission_requested")])
def test_review_answers_map_to_states(receiver, answer, reject, state):
    send(receiver, event(answer=answer, reject=reject))
    assert receiver.store.get("a" * 24)["status"] == state


def test_an_answer_only_counts_once_the_review_is_completed(receiver):
    send(receiver, event(answer="GREEN", status="queued"))
    assert receiver.store.get("a" * 24)["status"] == "pending"


def test_other_event_types_set_their_state_and_unknown_types_are_recorded_only(receiver):
    send(receiver, event("applicantPending", created="2026-12-18 08:00:01.000"))
    assert receiver.store.get("a" * 24)["status"] == "pending"
    send(receiver, event("applicantOnHold", created="2026-12-18 08:00:02.000"))
    assert receiver.store.get("a" * 24)["status"] == "onHold"
    assert send(receiver, event("applicantTagsChanged", created="2026-12-18 08:00:03.000")) == (200, "recorded")
    assert receiver.store.get("a" * 24)["status"] == "onHold"


def test_a_repeated_delivery_is_dropped_and_applies_once(receiver):
    payload = event(answer="GREEN")
    assert send(receiver, payload) == (200, "applied")
    assert send(receiver, payload) == (200, "duplicate")
    assert len(receiver.store.deliveries()) == 1


def test_a_late_older_event_does_not_overwrite_a_newer_one(receiver):
    send(receiver, event(answer="GREEN", created="2026-12-18 09:00:00.000"))
    assert send(receiver, event(answer="RED", reject="FINAL", created="2026-12-18 08:00:00.000")) == (200, "stale")
    assert receiver.store.get("a" * 24)["status"] == "approved"


def test_a_newer_event_replaces_an_older_one(receiver):
    send(receiver, event("applicantPending", created="2026-12-18 08:00:00.000"))
    send(receiver, event(answer="GREEN", created="2026-12-18 08:05:00.000"))
    assert receiver.store.get("a" * 24)["status"] == "approved"


def test_test_and_sandbox_events_change_nothing_by_default(receiver):
    assert send(receiver, event(answer="GREEN", testMode=True))[1] == "test event ignored"
    assert send(receiver, event(answer="GREEN", sandboxMode=True, created="x"))[1] == "sandbox event ignored"
    assert receiver.store.get("a" * 24) is None
    sandbox_ok = Receiver(Store(), SECRET, accept_sandbox=True)
    assert send(sandbox_ok, event(answer="GREEN", sandboxMode=True))[1] == "applied"


@pytest.mark.parametrize("raw", [b"not json", b"[]", b'{"type":"applicantReviewed"}',
                                 b'{"type":"applicantReviewed","applicantId":"a","createdAtMs":"1"}'])
def test_unreadable_signed_bodies_are_dead_lettered_without_the_body(receiver, raw):
    headers = {"X-Payload-Digest": payload_digest(SECRET, raw), "X-Payload-Digest-Alg": "HMAC_SHA256_HEX"}
    assert receiver.handle(headers, raw)[0] == 400
    letters = receiver.store.dead_letters()
    assert len(letters) == 1 and letters[0]["size"] == len(raw)
    assert set(letters[0]) == {"id", "reason", "body_sha256", "size", "received_at"}
    assert raw.decode() not in " ".join(str(v) for v in letters[0].values())
    assert receiver.store.deliveries() == []


def test_a_store_failure_answers_500_and_the_resend_is_applied_not_dropped(receiver, monkeypatch):
    real = receiver.store.process
    state = {"fail": True}

    def flaky(*a, **k):
        if state["fail"]:
            state["fail"] = False
            raise RuntimeError("disk full")
        return real(*a, **k)

    monkeypatch.setattr(receiver.store, "process", flaky)
    payload = event(answer="GREEN")
    assert send(receiver, payload)[0] == 500
    assert receiver.store.get("a" * 24) is None
    assert send(receiver, payload) == (200, "applied")


def test_a_failure_inside_the_transaction_leaves_no_claimed_delivery():
    store = Store()
    # The applicant update runs first, then the delivery insert fails: the update must be undone too.
    store.db.execute("create trigger boom before insert on deliveries when new.key = 'k1' "
                     "begin select raise(abort, 'no'); end")
    store.process("k0", "a" * 24, "applicantPending", "u", "pending", None, None, "1")
    with pytest.raises(Exception):
        store.process("k1", "a" * 24, "applicantReviewed", "u", "approved", "GREEN", None, "2")
    assert [d["key"] for d in store.deliveries()] == ["k0"]
    assert store.get("a" * 24)["status"] == "pending"
    assert store.db.in_transaction is False


def test_parallel_deliveries_of_one_event_apply_once(receiver):
    headers, raw = webhook_request(event(answer="GREEN"), SECRET)
    results = []

    def go():
        results.append(receiver.handle(headers, raw)[1])

    threads = [threading.Thread(target=go) for _ in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(results).count("applied") == 1 and results.count("duplicate") == 11


def test_review_state_refuses_a_completed_review_with_no_answer():
    with pytest.raises(ValueError):
        review_state(event(status="completed"))


# ---------------------------------------------------------------- end to end over HTTP, with the vendor's resend rule

def test_resends_follow_the_vendors_rules_end_to_end(monkeypatch):
    store = Store()
    receiver = Receiver(store, SECRET)
    server, url = serve_in_thread(receiver)
    try:
        headers, raw = webhook_request(event(answer="GREEN"), SECRET)
        real = store.process
        failures = {"n": 2}

        def flaky(*a, **k):
            if failures["n"]:
                failures["n"] -= 1
                raise RuntimeError("down")
            return real(*a, **k)

        monkeypatch.setattr(store, "process", flaky)
        assert deliver_with_resends(url, headers, raw) == [500, 500, 200]
        assert deliver(url, headers, raw) == 200
        assert [d["outcome"] for d in store.deliveries()] == ["applied"]
        forged = dict(headers, **{"X-Payload-Digest": "0" * 64})
        assert deliver_with_resends(url, forged, raw) == [401]  # permanent: never resent
    finally:
        server.shutdown()


# ---------------------------------------------------------------- seeded random worlds against an oracle

@pytest.mark.parametrize("seed", range(60))
def test_any_order_with_duplicates_ends_at_the_latest_event(seed):
    rng = random.Random(seed)
    receiver = Receiver(Store(), SECRET)
    states = [("applicantPending", None, None), ("applicantOnHold", None, None),
              ("applicantReviewed", "GREEN", None), ("applicantReviewed", "RED", "RETRY"),
              ("applicantReviewed", "RED", "FINAL")]
    events = []
    for i in range(rng.randint(2, 8)):
        kind, answer, reject = rng.choice(states)
        events.append(event(kind, created=f"2026-12-18 08:{i:02d}:00.000", answer=answer, reject=reject))
    feed = events + [rng.choice(events) for _ in range(rng.randint(0, 6))]
    rng.shuffle(feed)
    for payload in feed:
        assert send(receiver, payload)[0] == 200
    newest = max(events, key=lambda e: e["createdAtMs"])
    expected = review_state(newest)[0]
    assert receiver.store.get("a" * 24)["status"] == expected
    assert len(receiver.store.deliveries()) == len(events)
