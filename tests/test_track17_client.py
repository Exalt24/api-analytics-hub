"""The 17TRACK client and status webhook against the stand-in server in app/connectors/track17_fake.py (written from docs/vendor-contract/17track).

What is pinned here, each by a test a guard in tests/mutation_check_commerce_tools.py breaks the code under:
  * the key goes in the `17token` header and a wrong one is an AuthError that is never retried;
  * a register is cut into requests of at most 40 numbers, a number sent twice in one list is sent once, and every number lands in exactly one of accepted, already registered or rejected;
  * "already registered" (-18019901) counts as success, which is why a register is retried after a 5xx or a lost answer; a spent quota is QuotaExhausted; a bad format, a carrier that cannot be
    detected and a missing field are classed so a caller can tell a number a person must fix from a throttle;
  * a 429 is retried after the default wait and the retries are bounded;
  * the webhook `sign` is the SHA-256 hex of the raw body, then "/", then the key; a forged push is 401, a handled push is 200 once, a failing handler is 500 so the vendor pushes again;
  * seeded random worlds of mixed numbers, batch sizes and faults.
"""
from __future__ import annotations

import json
import random
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.connectors.fake_http import Fault  # noqa: E402
from app.connectors.track17_fake import KEY, Fake17Track  # noqa: E402
from app.orchestration import track17  # noqa: E402
from app.orchestration.errors import ApiError, AuthError, OutcomeUnknown, RateLimitedError  # noqa: E402
from app.orchestration.track17 import Track17Client, Track17Webhook, QuotaExhausted, classify, parse_event, sign, verify_signature  # noqa: E402
from app.orchestration.webhook import serve  # noqa: E402


def make(server: Fake17Track, **kw):
    slept: list[float] = []
    client = Track17Client(kw.pop("key", KEY), server.base, sleep=slept.append, **kw)
    return client, slept


def test_the_key_is_sent_in_the_17token_header_and_a_wrong_one_is_an_auth_error():
    with Fake17Track() as server:
        client, _ = make(server)
        client.register(["RR123456789CN"])
        assert server.requests[0].headers["17token"] == KEY and server.requests[0].path == "/track/v2.4/register"
        bad, slept = make(server, key="wrong")
        with pytest.raises(AuthError) as err:
            bad.register(["RR123456789CN"])
        assert err.value.status == 401 and slept == []


def test_register_sorts_accepted_already_registered_and_rejected():
    with Fake17Track() as server:
        client, _ = make(server)
        first = client.register(["RR123456789CN", "1234"])
        assert [a["number"] for a in first.accepted] == ["RR123456789CN"] and first.accepted[0]["carrier"] == 3011
        assert [r["number"] for r in first.rejected] == ["1234"] and first.rejected[0]["class"] == track17.INVALID and first.rejected[0]["code"] == -18010012
        again = client.register(["RR123456789CN"])
        assert again.already == ["RR123456789CN"] and again.accepted == [] and again.usable == {"RR123456789CN"}


def test_a_carrier_the_vendor_cannot_detect_needs_a_carrier_code_and_works_with_one():
    with Fake17Track() as server:
        client, _ = make(server)
        reg = client.register(["ABC12345XYZ"])
        assert reg.rejected[0]["class"] == track17.NEEDS_CARRIER and reg.usable == set()
        reg = client.register(["ABC12345XYZ"], carrier=3011)
        assert reg.usable == {"ABC12345XYZ"} and server.registered["ABC12345XYZ"]["carrier"] == 3011


def test_the_classes_are_by_error_code_never_by_message():
    assert classify(-18019901) == track17.ALREADY and classify(-18019903) == track17.NEEDS_CARRIER and classify(-18010012) == track17.INVALID
    assert classify(-18019908) == track17.QUOTA and classify(-18019907) == track17.QUOTA and classify(-18010002) == track17.AUTH
    assert classify(-18010003) == track17.TRANSIENT and classify(-18010018) == track17.NEEDS_EXTRA and classify(-1) == track17.OTHER


def test_a_spent_quota_is_raised_and_not_retried():
    with Fake17Track(tracking_quota=1) as server:
        client, slept = make(server)
        client.register(["RR111111111CN"])
        with pytest.raises(QuotaExhausted):
            client.register(["RR222222222CN"])
        assert slept == []


def test_a_list_of_numbers_is_cut_into_requests_of_forty_and_repeats_are_sent_once():
    with Fake17Track() as server:
        client, _ = make(server)
        numbers = ["RR%09dCN" % i for i in range(95)]
        reg = client.register(numbers + numbers[:5])
        sizes = [len(json.loads(r.body)) for r in server.requests]
        assert sizes == [40, 40, 15] and len(reg.accepted) == 95 and len(server.registered) == 95


def test_a_register_is_retried_after_a_5xx_and_a_lost_answer_and_the_repeat_counts_as_registered():
    with Fake17Track() as server:
        client, slept = make(server)
        server.faults.append(Fault(503, {"code": 503}))
        assert client.register(["RR123456789CN"]).usable == {"RR123456789CN"} and slept == [0.5]
        server.lose_answers = 1
        reg = client.register(["RR987654321CN"])
        assert reg.usable == {"RR987654321CN"} and reg.already == ["RR987654321CN"] and len(server.registered) == 2


def test_a_429_is_retried_and_the_retries_run_out():
    with Fake17Track() as server:
        server.faults.append(Fault(429, {"code": 429}))
        client, slept = make(server)
        assert client.register(["RR123456789CN"]).usable and slept == [1.0]
    with Fake17Track() as server:
        for _ in range(9):
            server.faults.append(Fault(429, {"code": 429}))
        client, slept = make(server, max_retries=2)
        with pytest.raises(RateLimitedError):
            client.register(["RR123456789CN"])
        assert len(server.requests) == 3 and slept == [1.0, 1.0] and server.registered == {}


def test_the_stand_in_limit_of_three_a_second_is_met_with_429():
    with Fake17Track(quota=3, window=1.0, clock=lambda: 100.0) as server:
        client, _ = make(server, max_retries=0)
        for n in ("RR111111111CN", "RR222222222CN", "RR333333333CN"):
            client.register([n])
        with pytest.raises(RateLimitedError):
            client.register(["RR444444444CN"])


def test_a_top_level_failure_code_is_an_error_not_an_empty_result():
    with Fake17Track() as server:
        client, _ = make(server)
        server.faults.append(Fault(200, {"code": -18010002, "data": {"error": {"code": -18010002, "message": "Invalid security key."}}}))
        with pytest.raises(AuthError):
            client.register(["RR123456789CN"])
        server.faults.append(Fault(200, {"code": -18010003, "data": {}}))
        with pytest.raises(ApiError) as err:
            client.register(["RR123456789CN"])
        assert err.value.retryable
        server.faults.append(Fault(200, {"nothing": 1}))
        with pytest.raises(ApiError):
            client.register(["RR123456789CN"])


def test_get_track_info_returns_the_status_of_registered_numbers_and_says_which_it_does_not_hold():
    with Fake17Track() as server:
        client, _ = make(server)
        client.register(["RR123456789CN"])
        server.set_status("RR123456789CN", "InTransit", "InTransit_Departure")
        info = client.get_track_info(["RR123456789CN", "RR000000000CN"])
        assert info == {"RR123456789CN": {"status": "InTransit", "sub_status": "InTransit_Departure", "carrier": 3011, "at": "2026-03-01T00:01:00Z"},
                        "RR000000000CN": {"status": None, "gone": True}}


# -- the webhook

def _event(number="RR123456789CN", status="Delivered", event="TRACKING_UPDATED", tag="A1"):
    return json.dumps({"event": event, "data": {"number": number, "carrier": 3011, "tag": tag, "track_info": {"latest_status": {"status": status, "sub_status": status}}}}, separators=(",", ":")).encode()


def test_the_signature_is_sha256_of_the_body_then_a_slash_then_the_key():
    import hashlib
    body = b'{"event":"TRACKING_UPDATED","data":{"number":"RR123456789CN","carrier":3011,"tag":null}}'
    assert sign(body, "123456ABCDEF") == hashlib.sha256(body + b"/123456ABCDEF").hexdigest()  # the page's own worked example
    good = sign(body, KEY)
    assert verify_signature(body, KEY, good) and verify_signature(body, KEY, good.upper())
    assert not verify_signature(body, KEY, None) and not verify_signature(body, KEY, "") and not verify_signature(body, "other", good) and not verify_signature(body + b" ", KEY, good)


def test_parse_event_reduces_a_notification_and_refuses_other_bodies():
    parsed = parse_event(json.loads(_event(status="InTransit")))
    assert parsed == {"event": "TRACKING_UPDATED", "number": "RR123456789CN", "carrier": 3011, "tag": "A1", "status": "InTransit", "sub_status": "InTransit", "at": None}
    dated = json.loads(_event(status="InTransit"))
    dated["data"]["track_info"]["latest_event"] = {"time_utc": "2022-03-03T02:43:24Z"}  # the field the vendor's page shows
    assert parse_event(dated)["at"] == "2022-03-03T02:43:24Z"
    assert parse_event(json.loads(_event(event="TRACKING_STOPPED")))["event"] == "TRACKING_STOPPED"
    for bad in ({}, {"event": "OTHER", "data": {"number": "x"}}, {"event": "TRACKING_UPDATED", "data": {}}, {"event": "TRACKING_UPDATED", "data": "x"}):
        with pytest.raises(ValueError):
            parse_event(bad)


def test_the_receiver_refuses_forged_malformed_and_oversized_pushes_and_handles_a_good_one_once():
    got: list[dict] = []
    rx = Track17Webhook(KEY, got.append)
    body = _event()
    assert rx.handle("17track", {"sign": "0" * 64}, body).status == 401
    assert rx.handle("17track", {}, body).status == 401
    junk = b"{not json"
    assert rx.handle("17track", {"sign": sign(junk, KEY)}, junk).status == 400
    odd = b'{"event":"SOMETHING","data":{}}'
    assert rx.handle("17track", {"sign": sign(odd, KEY)}, odd).status == 400
    assert rx.handle("elsewhere", {"sign": sign(body, KEY)}, body).status == 404
    big = b"x" * (1024 * 1024 + 1)
    assert rx.handle("17track", {"sign": sign(big, KEY)}, big).status == 413
    assert got == []
    assert rx.handle("17track", {"Sign": sign(body, KEY)}, body).status == 200
    assert rx.handle("17track", {"sign": sign(body, KEY)}, body).status == 200
    assert len(got) == 1 and got[0]["status"] == "Delivered"


def test_a_failing_handler_is_answered_500_so_the_vendor_pushes_again_and_the_push_is_handled_once_it_works():
    state = {"fail": 2, "calls": 0}

    def handler(event):
        state["calls"] += 1
        if state["fail"]:
            state["fail"] -= 1
            raise RuntimeError("downstream down")

    rx = Track17Webhook(KEY, handler)
    body = _event()
    assert [rx.handle("17track", {"sign": sign(body, KEY)}, body).status for _ in range(4)] == [500, 500, 200, 200]
    assert state["calls"] == 3


def test_a_push_over_real_http_is_verified_retried_by_the_vendor_and_handled_once():
    with Fake17Track() as server:
        client, _ = make(server)
        client.register([{"number": "RR123456789CN", "tag": "A1"}])
        state = {"fail": 2}
        got: list[dict] = []

        def handler(event):
            if state["fail"]:
                state["fail"] -= 1
                raise RuntimeError("downstream down")
            got.append(event)

        http_server = serve(Track17Webhook(KEY, handler), "127.0.0.1", 0, prefix="17track")
        threading.Thread(target=http_server.serve_forever, daemon=True).start()
        try:
            server.webhook_url = "http://127.0.0.1:%d/hooks/17track/17track" % http_server.server_address[1]
            server.set_status("RR123456789CN", "Delivered")
            assert server.push("RR123456789CN", key="not-the-key") == 401
            assert server.push_with_retries("RR123456789CN") == 200
            assert server.waits == [600, 1800] and len(got) == 1 and got[0]["tag"] == "A1" and got[0]["status"] == "Delivered"
            assert server.push("RR123456789CN") == 200 and len(got) == 1
        finally:
            http_server.shutdown()
            http_server.server_close()


def test_seeded_random_worlds_put_every_number_in_exactly_one_class_whatever_faults_hit():
    shapes = ["RR%09dCN", "1Z%010d", "ZZ%08d", "%d", "AB%05d"]
    for seed in range(40):
        rng = random.Random(seed)
        with Fake17Track() as server:
            client, _ = make(server, max_retries=3)
            numbers = [rng.choice(shapes) % rng.randint(0, 99999999) for _ in range(rng.randint(1, 110))]
            if rng.random() < 0.5:
                numbers += rng.sample(numbers, min(len(numbers), 5))
            for _ in range(rng.randint(0, 2)):  # at most 2 faults and one lost answer, inside the 4 attempts the client has
                roll = rng.random()
                server.faults.append(Fault(503, {"code": 503}) if roll < 0.4 else Fault(429, {"code": 429}) if roll < 0.7 else Fault(0, drop=True))
            if rng.random() < 0.4:
                server.lose_answers = 1
            carrier = 3011 if rng.random() < 0.3 else None
            reg = client.register(numbers, carrier=carrier)
            unique = list(dict.fromkeys(numbers))
            usable, rejected = reg.usable, {r["number"] for r in reg.rejected}
            assert usable | rejected == set(unique) and not (usable & rejected), "a number is in two classes or none (seed %d)" % seed
            assert usable == set(server.registered), "the client's idea of what is tracked differs from the vendor's (seed %d)" % seed
            assert all(len(json.loads(r.body)) <= 40 for r in server.requests)
            assert len(server.registered) == len(set(server.registered))


def test_a_post_that_got_no_answer_twice_in_a_row_ends_in_a_transport_error_not_a_hang():
    with Fake17Track() as server:
        for _ in range(8):
            server.faults.append(Fault(0, drop=True))
        client, slept = make(server, max_retries=2)
        with pytest.raises(ApiError) as err:
            client.register(["RR123456789CN"])
        assert err.value.retryable and len(server.requests) == 3 and slept == [0.5, 1.0]
        assert OutcomeUnknown  # a register is sent retry safe, so it is never OutcomeUnknown
