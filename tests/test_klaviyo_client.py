"""The Klaviyo client against the stand-in server in app/connectors/klaviyo_fake.py (written from docs/vendor-contract/klaviyo).

What is pinned here, each by a test a guard in tests/mutation_check_commerce_tools.py breaks the code under:
  * every call carries the key, the revision and the JSON:API media type, and a wrong key is an AuthError that is never retried;
  * a 429 waits exactly the Retry-After the vendor sent, and a wait past the cap is handed back without sleeping;
  * an event WITH a unique_id is retried after a 5xx or a lost answer (the vendor records the first only); an event WITHOUT one is sent once and a lost answer is OutcomeUnknown;
  * a backfill event records without triggering a flow; a profile import answers created or updated; a list add is cut into chunks of 1000;
  * seeded random worlds: whatever faults hit, no unique_id is recorded twice and every event the caller was told succeeded is recorded.
"""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.connectors.fake_http import Fault  # noqa: E402
from app.connectors.klaviyo_fake import API_KEY, FakeKlaviyo  # noqa: E402
from app.orchestration.errors import ApiError, AuthError, OutcomeUnknown, RateLimitedError  # noqa: E402
from app.orchestration.klaviyo import MAX_LIST_ADD, REVISION, KlaviyoClient  # noqa: E402

EMAIL = {"email": "sarah.mason@example.com"}


def make(server: FakeKlaviyo, **kw):
    slept: list[float] = []
    client = KlaviyoClient(kw.pop("key", API_KEY), server.url, sleep=slept.append, **kw)
    return client, slept


def test_every_call_carries_the_key_the_revision_and_the_media_type():
    with FakeKlaviyo() as server:
        client, _ = make(server)
        client.track_event("Viewed Product", EMAIL, properties={"Brand": "Kids Book"}, unique_id="u1")
        seen = server.requests[0]
        assert seen.headers["authorization"] == "Klaviyo-API-Key " + API_KEY
        assert seen.headers["revision"] == REVISION == "2026-10-15"
        assert seen.headers["content-type"] == "application/vnd.api+json" and seen.headers["accept"] == "application/vnd.api+json"
        assert seen.path == "/api/events"


def test_the_unique_id_is_in_the_event_body_so_the_vendor_can_drop_a_repeat():
    with FakeKlaviyo() as server:
        client, _ = make(server)
        client.track_event("Order Shipped", EMAIL, unique_id="shipped:A1")
        client.track_event("Order Shipped", EMAIL)
        with_id, without_id = (json.loads(r.body)["data"]["attributes"] for r in server.requests)
        assert with_id["unique_id"] == "shipped:A1" and "unique_id" not in without_id


def test_a_wrong_key_is_an_auth_error_and_is_not_retried():
    with FakeKlaviyo() as server:
        client, slept = make(server, key="wrong")
        with pytest.raises(AuthError) as err:
            client.track_event("x", EMAIL, unique_id="u")
        assert err.value.status == 401 and "Missing or invalid private API key." in err.value.messages
        assert len(server.requests) == 1 and slept == []


def test_the_revision_is_sent_as_given():
    with FakeKlaviyo() as server:
        client, _ = make(server, revision="2026-10-15.pre")
        client.track_event("x", EMAIL, unique_id="u")
        assert server.requests[0].headers["revision"] == "2026-10-15.pre"
        bad, _ = make(server, revision="latest")
        with pytest.raises(ApiError) as err:
            bad.track_event("x", EMAIL, unique_id="u")
        assert err.value.status == 400 and "revision" in err.value.messages[0].lower()


def test_an_event_records_the_metric_value_and_properties_and_creates_the_profile():
    with FakeKlaviyo() as server:
        client, _ = make(server)
        client.track_event("Order Shipped", {**EMAIL, "first_name": "Sarah"}, properties={"order_id": "A1"}, value=9.99, value_currency="USD", unique_id="shipped:A1")
        (event,) = server.events
        assert event["metric"] == "Order Shipped" and event["value"] == 9.99 and event["currency"] == "USD" and event["properties"] == {"order_id": "A1"}
        assert server.profiles["email:sarah.mason@example.com"]["attributes"]["first_name"] == "Sarah"


def test_a_backfill_event_is_recorded_without_triggering_a_flow_and_a_live_one_triggers_it():
    with FakeKlaviyo() as server:
        server.flows["Order Shipped"] = "Shipping confirmation"
        client, _ = make(server)
        client.track_event("Order Shipped", EMAIL, unique_id="old", backfill=True)
        assert len(server.events) == 1 and server.flow_runs == []
        client.track_event("Order Shipped", EMAIL, unique_id="new")
        assert [r["flow"] for r in server.flow_runs] == ["Shipping confirmation"]


def test_nothing_is_sent_for_an_event_that_cannot_be_valid():
    with FakeKlaviyo() as server:
        client, _ = make(server)
        with pytest.raises(ValueError):
            client.track_event("", EMAIL)
        with pytest.raises(ValueError):
            client.track_event("x", {"first_name": "No identifier"})
        with pytest.raises(ValueError):
            client.track_event("x", EMAIL, properties={"p%d" % i: i for i in range(401)})
        assert server.requests == []


def test_a_bad_event_carries_the_vendors_detail_and_is_not_retried():
    with FakeKlaviyo() as server:
        client, slept = make(server)
        with pytest.raises(ApiError) as err:
            client.track_event("x", EMAIL, time_iso="1980-01-01T00:00:00+00:00", unique_id="u")
        assert err.value.status == 400 and err.value.messages == ["time must be after 1990 and at most one year ahead."] and not err.value.retryable
        assert len(server.requests) == 1 and slept == []


def test_a_429_waits_exactly_the_retry_after_and_then_succeeds():
    with FakeKlaviyo() as server:
        server.faults.append(Fault(429, {"errors": [{"detail": "slow"}]}, {"Retry-After": "7"}))
        client, slept = make(server)
        client.track_event("x", EMAIL, unique_id="u")
        assert slept == [7.0] and len(server.requests) == 2 and len(server.events) == 1


def test_a_wait_longer_than_the_cap_is_handed_back_and_never_slept():
    with FakeKlaviyo() as server:
        server.faults.append(Fault(429, {"errors": [{"detail": "slow"}]}, {"Retry-After": "300"}))
        client, slept = make(server, max_wait=60.0)
        with pytest.raises(RateLimitedError) as err:
            client.track_event("x", EMAIL, unique_id="u")
        assert err.value.retry_after == 300.0 and slept == [] and server.events == []


def test_the_stand_in_quota_makes_a_burst_wait_for_the_window():
    with FakeKlaviyo(quota=2, retry_after=3) as server:
        client, slept = make(server, max_retries=0)
        client.track_event("x", EMAIL, unique_id="1")
        client.track_event("x", EMAIL, unique_id="2")
        with pytest.raises(RateLimitedError) as err:
            client.track_event("x", EMAIL, unique_id="3")
        assert err.value.retry_after == 3.0 and len(server.events) == 2


def test_an_event_with_a_unique_id_is_retried_after_a_5xx_and_recorded_once():
    with FakeKlaviyo() as server:
        server.faults.append(Fault(503, {"errors": [{"detail": "down"}]}))
        client, slept = make(server)
        client.track_event("Order Shipped", EMAIL, unique_id="shipped:A1")
        assert len(server.requests) == 2 and slept == [0.5] and len(server.events) == 1


def test_an_event_with_a_unique_id_whose_answer_was_lost_is_retried_and_still_recorded_once():
    with FakeKlaviyo() as server:
        server.lose_answers = 1
        client, _ = make(server)
        client.track_event("Order Shipped", EMAIL, unique_id="shipped:A1")
        assert len(server.requests) == 2 and len(server.events) == 1


def test_an_event_without_a_unique_id_is_never_resent_after_a_5xx_or_a_lost_answer():
    with FakeKlaviyo() as server:
        client, slept = make(server)
        server.faults.append(Fault(503, {"errors": [{"detail": "down"}]}))
        with pytest.raises(OutcomeUnknown):
            client.track_event("x", EMAIL)
        assert len(server.requests) == 1 and slept == []
        server.lose_answers = 1
        with pytest.raises(OutcomeUnknown):
            client.track_event("x", EMAIL, time_iso="2026-12-10T00:00:00+00:00")
        assert len(server.requests) == 2 and len(server.events) == 1


def test_two_events_in_one_second_without_a_unique_id_collapse_on_the_vendor_side():
    with FakeKlaviyo(clock=lambda: 1_800_000_000.4) as server:
        client, _ = make(server)
        client.track_event("x", EMAIL)
        client.track_event("x", EMAIL)
        assert len(server.events) == 1
        client.track_event("x", EMAIL, unique_id="distinct")
        assert len(server.events) == 2


def test_a_profile_import_answers_created_then_updated_with_the_same_id():
    with FakeKlaviyo() as server:
        client, _ = make(server)
        first = client.upsert_profile({"email": "a@example.com", "first_name": "A"})
        second = client.upsert_profile({"email": "a@example.com", "first_name": "B"})
        assert first[1] is True and second[1] is False and first[0] == second[0]
        assert server.profiles["email:a@example.com"]["attributes"]["first_name"] == "B"
        with pytest.raises(ValueError):
            client.upsert_profile({"first_name": "nobody"})


def test_a_list_add_is_cut_into_chunks_of_1000_and_repeats_are_dropped():
    with FakeKlaviyo() as server:
        server.add_list("L1")
        ids = ["P%05d" % i for i in range(2500)]
        for pid in ids:
            server.profiles[pid] = {"id": pid, "attributes": {}}
        client, _ = make(server)
        sent = client.add_profiles_to_list("L1", ids + ids[:10])
        posts = [r for r in server.requests if r.path.endswith("/relationships/profiles")]
        assert sent == 2500 and len(posts) == 3 and MAX_LIST_ADD == 1000
        assert server.lists["L1"] == set(ids)


def test_a_list_add_for_an_unknown_list_is_a_404_and_not_retried():
    with FakeKlaviyo() as server:
        client, slept = make(server)
        with pytest.raises(ApiError) as err:
            client.add_profiles_to_list("nope", ["P1"])
        assert err.value.status == 404 and slept == [] and len(server.requests) == 1


def test_seeded_random_worlds_never_record_a_unique_id_twice_and_never_lose_an_acknowledged_event():
    for seed in range(40):
        rng = random.Random(seed)
        with FakeKlaviyo() as server:
            client, slept = make(server, max_retries=3)
            profiles = ["p%d@example.com" % i for i in range(3)]
            acknowledged: set[tuple[str, str, str]] = set()
            sends_without_id = 0
            for step in range(rng.randint(10, 30)):
                kind = rng.random()
                if kind < 0.25:
                    server.faults.append(Fault(rng.choice([503, 500])))
                elif kind < 0.4:
                    server.faults.append(Fault(429, {"errors": [{"detail": "slow"}]}, {"Retry-After": str(rng.randint(0, 3))}))
                elif kind < 0.5:
                    server.lose_answers += 1
                elif kind < 0.55:
                    server.faults.append(Fault(0, drop=True))
                who = rng.choice(profiles)
                metric = rng.choice(["Order Shipped", "Order Delivered"])
                uid = rng.choice([None, "u%d" % rng.randint(0, 6)])
                before = len(server.requests)
                throttles = sum(1 for f in server.faults if f.status == 429)
                try:
                    client.track_event(metric, {"email": who}, unique_id=uid, time_iso="2026-12-10T0%d:00:00+00:00" % rng.randint(0, 9))
                    if uid:
                        acknowledged.add(("email:" + who, metric, uid))
                except (OutcomeUnknown, ApiError):
                    pass
                if uid is None:
                    sends_without_id += 1
                    # A 429 was rejected, never applied, so resending after one is right; a 5xx or a dropped answer is not.
                    assert 1 <= len(server.requests) - before <= 1 + throttles, "an event with no unique_id was resent after more than a 429 (seed %d)" % seed
            recorded = [(e["profile"], e["metric"], e["unique_id"]) for e in server.events if e["unique_id"]]
            assert len(recorded) == len(set(recorded)), "a unique_id was recorded twice (seed %d)" % seed
            assert acknowledged <= set(recorded), "an acknowledged event is missing (seed %d)" % seed
            assert all(s >= 0 for s in slept)
