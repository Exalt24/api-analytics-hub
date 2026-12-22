"""The Australia Post clients and both call examples, against the stand-in server in app/connectors/auspost_fake.py. Nothing here talks to Australia Post."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from app.connectors.auspost_fake import FakeAusPost
from app.connectors.fake_http import Fault
from app.orchestration.auspost import MalformedReply, Parcel, PostageClient, TrackingClient, cents
from app.orchestration.errors import ApiError, AuthError, RateLimitedError

ROOT = Path(__file__).resolve().parent.parent
PARCEL = Parcel("2000", "3000", 22, 16, 7.7, 1.5)
EVENTS = [("Delivered", "ALEXANDRIA NSW", "2014-05-30T14:43:09+10:00"), ("With Australia Post for delivery today", "", "2014-05-30T06:08:51+10:00")]


@pytest.fixture
def server():
    with FakeAusPost() as fake:
        fake.add_parcel("AP1", EVENTS)
        yield fake


@pytest.fixture
def waits():
    return []


def postage(server, waits, key=None):
    return PostageClient(key or server.pac_key, base_url=server.url, sleep=waits.append)


def tracking(server, waits, password=None, account=None, **kwargs):
    return TrackingClient(server.api_key, password or server.password, account or server.account_number, base_url=server.url, sleep=waits.append, **kwargs)


def test_services_are_listed_with_prices_in_cents(server, waits):
    assert [(s.code, s.price_cents) for s in postage(server, waits).services(PARCEL)] == [("AUS_PARCEL_REGULAR", 1240), ("AUS_PARCEL_EXPRESS", 1740)]
    assert server.requests[0].headers["auth-key"] == server.pac_key
    assert server.requests[0].query == {"from_postcode": "2000", "to_postcode": "3000", "length": "22", "width": "16", "height": "7.7", "weight": "1.5"}


def test_calculate_prices_the_chosen_service(server, waits):
    quote = postage(server, waits).calculate(PARCEL, "AUS_PARCEL_EXPRESS")
    assert (quote.service, quote.total_cents, quote.delivery_time) == ("Express Post", 1740, "Delivered in 4 business days")
    assert server.requests[0].query["service_code"] == "AUS_PARCEL_EXPRESS"


def test_a_single_service_written_as_an_object_is_read(server, waits):
    server.faults.append(Fault(200, {"services": {"service": {"code": "A", "name": "B", "price": "1.05"}}}))
    assert [s.price_cents for s in postage(server, waits).services(PARCEL)] == [105]


@pytest.mark.parametrize("bad", [None, "", "abc", "-1.00", "1.005", "NaN", "Infinity", 12.4])
def test_a_bad_price_is_refused(bad):
    with pytest.raises(MalformedReply):
        cents(bad)


@pytest.mark.parametrize("parcel", [Parcel("200", "3000", 1, 1, 1, 1), Parcel("2000", "30a0", 1, 1, 1, 1), Parcel("2000", "3000", 0, 1, 1, 1),
                                    Parcel("2000", "3000", 1, 1, 1, float("nan")), Parcel("2000", "3000", 1, float("inf"), 1, 1)])
def test_a_bad_parcel_is_refused_before_any_request(server, waits, parcel):
    with pytest.raises(ValueError):
        postage(server, waits).services(parcel)
    assert server.requests == []


def test_a_wrong_postage_key_is_an_auth_error_and_is_not_retried(server, waits):
    with pytest.raises(AuthError):
        postage(server, waits, key="wrong").calculate(PARCEL, "AUS_PARCEL_REGULAR")
    assert len(server.requests) == 1 and waits == []


@pytest.mark.parametrize("kwargs", [{"password": "wrong"}, {"account": "9999999999"}])
def test_wrong_tracking_credentials_are_an_auth_error(server, waits, kwargs):
    with pytest.raises(AuthError):
        tracking(server, waits, **kwargs).track(["AP1"])
    assert len(server.requests) == 1


def test_tracking_reads_status_events_and_a_bad_id_side_by_side(server, waits):
    good, bad = tracking(server, waits).track(["AP1", "NOPE"])
    assert (good.status, good.errors) == ("Delivered", [])
    assert [(e.description, e.location) for e in good.events] == [("Delivered", "ALEXANDRIA NSW"), ("With Australia Post for delivery today", None)]
    assert bad.errors == [("ESB-10001", "Invalid tracking ID")] and bad.status is None


def test_more_than_ten_ids_go_in_chunks_and_duplicates_once(server, waits):
    ids = ["ID%d" % n for n in range(23)]
    results = tracking(server, waits).track(ids + ["ID0", " ", ""])
    assert [r.tracking_id for r in results] == ids
    assert [len(r.query["tracking_ids"].split(",")) for r in server.requests] == [10, 10, 3]


def test_an_id_the_answer_leaves_out_is_reported(server, waits):
    server.faults.append(Fault(200, {"tracking_results": []}))
    assert tracking(server, waits).track(["AP1"])[0].errors[0][0] == "NOT_RETURNED"


def test_the_nested_items_and_consignment_layouts_are_read(server, waits):
    event = {"description": "In transit", "date": "2024-08-07T14:36:11+10:00"}
    server.faults.append(Fault(200, {"tracking_results": [
        {"tracking_id": "A", "trackable_items": [{"consignment_id": "A", "items": [{"status": "Delivered", "events": [event]}]}]},
        {"tracking_id": "B", "consignment": {"status": "Awaiting Collection", "events": [event]}, "trackable_items": [{"status": "In Transit", "events": [event, event]}]},
    ]}))
    nested, star = tracking(server, waits).track(["A", "B"])
    assert (nested.status, len(nested.events)) == ("Delivered", 1)
    assert (star.status, len(star.events)) == ("Awaiting Collection", 1)


def test_a_rate_limit_waits_the_minute_then_succeeds(server, waits):
    server.faults.append(Fault(429, {"errors": [{"message": "Too many requests", "error_code": "API_002"}]}))
    assert tracking(server, waits).track(["AP1"])[0].status == "Delivered"
    assert waits == [60.0]


def test_a_rate_limit_that_does_not_clear_stops_after_the_bounded_retries(server, waits):
    server.tracks_per_minute = 0
    with pytest.raises(RateLimitedError) as raised:
        tracking(server, waits).track(["AP1"])
    assert raised.value.messages == ["Too many requests"] and len(server.requests) == 3 and waits == [60.0, 60.0]


def test_the_eleventh_call_in_a_minute_is_limited_by_the_stand_in(server, waits):
    client = tracking(server, waits, max_retries=0)
    for _ in range(10):
        client.track(["AP1"])
    with pytest.raises(RateLimitedError):
        client.track(["AP1"])


def test_a_server_error_is_retried(server, waits):
    server.faults.append(Fault(503, {}))
    assert postage(server, waits).services(PARCEL)
    assert len(server.requests) == 2


def test_a_400_carries_the_vendor_message(server, waits):
    server.faults.append(Fault(400, {"errors": [{"code": "51101", "name": "TOO_MANY_AP_TRACKING_IDS", "message": "10 or less"}]}))
    with pytest.raises(ApiError) as raised:
        tracking(server, waits).track(["AP1"])
    assert raised.value.status == 400 and raised.value.messages == ["10 or less"]


@pytest.mark.parametrize("body", [b"<html>Sign in</html>", b'{"services": {"serv', [], {"other": 1}, {"services": []}, {"services": {}},
                                  {"services": {"service": ["x"]}}, {"services": {"service": [{"code": "A", "name": "B"}]}},
                                  {"services": {"service": [{"name": "B", "price": "1.00"}]}}])
def test_a_malformed_service_reply_is_not_read_as_no_services(server, waits, body):
    server.faults.append(Fault(200, body))
    with pytest.raises(MalformedReply):
        postage(server, waits).services(PARCEL)


@pytest.mark.parametrize("body", [{"postage_result": "x"}, {"postage_result": {"total_cost": "1.00"}}, {"postage_result": {"service": "A"}}])
def test_a_malformed_price_reply_is_refused(server, waits, body):
    server.faults.append(Fault(200, body))
    with pytest.raises(MalformedReply):
        postage(server, waits).calculate(PARCEL, "AUS_PARCEL_REGULAR")


@pytest.mark.parametrize("body", [b"not json", {}, {"tracking_results": "x"}, {"tracking_results": [{}]}, {"tracking_results": [{"tracking_id": "AP1"}]},
                                  {"tracking_results": [{"tracking_id": "AP1", "trackable_items": [{"events": [{"date": "d"}]}]}]},
                                  {"tracking_results": [{"tracking_id": "AP1", "trackable_items": [{"events": [{"description": "d"}]}]}]}])
def test_a_malformed_tracking_reply_is_refused(server, waits, body):
    server.faults.append(Fault(200, body))
    with pytest.raises(MalformedReply):
        tracking(server, waits).track(["AP1"])


def run_example(server, command, tracking_id, **override):
    env = {**os.environ, "AUSPOST_BASE_URL": server.url, "AUSPOST_PAC_KEY": server.pac_key, "AUSPOST_API_KEY": server.api_key,
           "AUSPOST_PASSWORD": server.password, "AUSPOST_ACCOUNT_NUMBER": server.account_number, **override}
    return subprocess.run([*command, tracking_id], cwd=ROOT, env=env, capture_output=True, encoding="utf-8", timeout=60)


EXAMPLES = {"python": [sys.executable, "examples/auspost/quote_and_track.py"], "javascript": [shutil.which("node") or "node", "examples/auspost/quote-and-track.mjs"]}


@pytest.mark.parametrize("language", EXAMPLES)
def test_the_example_prices_and_tracks(server, language):
    if language == "javascript" and not shutil.which("node"):
        pytest.skip("node is not installed")
    done = run_example(server, EXAMPLES[language], "AP1")
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines() == ["Parcel Post: $12.40", "AP1: Delivered"]


@pytest.mark.parametrize("language", EXAMPLES)
def test_the_example_fails_on_a_wrong_key(server, language):
    if language == "javascript" and not shutil.which("node"):
        pytest.skip("node is not installed")
    done = run_example(server, EXAMPLES[language], "AP1", AUSPOST_PAC_KEY="wrong")
    assert done.returncode == 1 and done.stdout == ""
