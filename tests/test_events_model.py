# LIFESPAN: permanent (the ingest rules of the event collector, no database)
"""What the collector accepts and refuses, and the channel each touch belongs to. Pure functions only, so this runs everywhere.

Every refusal is paired with the same event accepted when it is made right, because a parser that refused everything would pass every negative case. The last test reads the batch the
browser SDK's own test wrote (sdk/contract/sample_batch.json) and parses it here, so the two ends cannot drift apart without one of the two suites going red.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.events import model  # noqa: E402

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def good(**over):
    event = {"event_id": "e" * 16, "name": "page_view", "anonymous_id": "a" * 10, "ts": "2026-12-01T11:59:00Z", "page_path": "/pricing"}
    event.update(over)
    return event


def refused(raw) -> str:
    with pytest.raises(ValueError) as caught:
        model.parse_event(raw, now=NOW)
    return str(caught.value)


def test_a_plain_event_is_accepted_and_keeps_its_fields():
    e = model.parse_event(good(user_id="user-1", props={"plan": "pro", "step": 2, "flag": True, "none": None}), now=NOW)
    assert (e.name, e.anonymous_id, e.user_id, e.page_path, e.channel) == ("page_view", "a" * 10, "user-1", "/pricing", "direct")
    assert e.occurred_at == datetime(2026, 12, 1, 11, 59, tzinfo=timezone.utc)
    assert e.props == {"plan": "pro", "step": 2, "flag": True, "none": None}


@pytest.mark.parametrize("field,value,fragment", [
    ("event_id", "short", "event_id"), ("event_id", "x" * 65, "event_id"), ("event_id", "has space " * 3, "event_id"), ("event_id", 7, "event_id"),
    ("name", "Page View", "snake_case"), ("name", "1st", "snake_case"), ("name", "a" * 65, "snake_case"), ("name", "", "snake_case"),
    ("anonymous_id", "x", "anonymous_id"), ("anonymous_id", None, "anonymous_id"),
    ("ts", "yesterday", "ISO"), ("ts", 1700000000, "ISO"), ("ts", "2026-12-01T11:59:00", "time zone"),
    ("page_path", "pricing", "start with /"),
])
def test_malformed_fields_are_refused_with_a_reason(field, value, fragment):
    assert fragment in refused(good(**{field: value}))


def test_a_missing_field_is_refused():
    for field in ("event_id", "name", "anonymous_id", "ts"):
        raw = good()
        del raw[field]
        assert refused(raw)
    assert model.parse_event(good(), now=NOW)   # the control: the same event whole is accepted


def test_event_time_must_be_near_the_server_clock():
    assert "ahead" in refused(good(ts="2026-12-01T12:06:00Z"))
    assert model.parse_event(good(ts="2026-12-01T12:04:59Z"), now=NOW)
    assert "older than 30 days" in refused(good(ts="2026-10-30T11:59:00Z"))
    assert model.parse_event(good(ts="2026-11-02T12:00:00Z"), now=NOW)


def test_a_time_with_an_offset_is_stored_as_utc():
    e = model.parse_event(good(ts="2026-12-01T19:59:00+08:00"), now=NOW)
    assert e.occurred_at == datetime(2026, 12, 1, 11, 59, tzinfo=timezone.utc)


def test_the_query_string_and_fragment_are_cut_off_the_path():
    assert model.parse_event(good(page_path="/checkout?token=abc&x=1#top"), now=NOW).page_path == "/checkout"
    assert model.parse_event(good(page_path="/a" + "b" * 600), now=NOW).page_path == "/a" + "b" * 510


@pytest.mark.parametrize("key", ["email", "E-mail", "userEmail", "phone_number", "password", "card_number", "cvv", "billing_address", "first_name", "api_token", "dob"])
def test_a_property_that_looks_like_personal_data_is_refused(key):
    assert "personal data" in refused(good(props={key: "x"}))


@pytest.mark.parametrize("key", ["plan", "step", "cart_total", "campaign", "sku", "orderId"])
def test_an_ordinary_property_name_is_accepted(key):
    assert model.parse_event(good(props={key: "x"}), now=NOW).props == {key: "x"}


def test_props_must_be_flat_and_few():
    assert "plain value" in refused(good(props={"a": {"b": 1}}))
    assert "plain value" in refused(good(props={"a": [1]}))
    assert "plain name" in refused(good(props={"bad key": 1}))
    assert "more than 20" in refused(good(props={"k%d" % i: i for i in range(21)}))
    assert len(model.parse_event(good(props={"k%d" % i: i for i in range(20)}), now=NOW).props) == 20
    assert "object" in refused(good(props=[1]))


def test_a_long_string_property_is_cut_not_refused():
    assert len(model.parse_event(good(props={"note": "x" * 500}), now=NOW).props["note"]) == 200


def test_money_is_whole_minor_units_with_a_currency():
    e = model.parse_event(good(value_minor=4999, currency="USD"), now=NOW)
    assert (e.value_minor, e.currency) == (4999, "USD")
    assert model.parse_event(good(value_minor=0, currency="PHP"), now=NOW).value_minor == 0
    assert "whole number" in refused(good(value_minor=49.99, currency="USD"))
    assert "whole number" in refused(good(value_minor=-1, currency="USD"))
    assert "whole number" in refused(good(value_minor=True, currency="USD"))
    assert "whole number" in refused(good(value_minor=10**13, currency="USD"))
    assert "currency" in refused(good(value_minor=100))
    assert "currency" in refused(good(value_minor=100, currency="usd"))
    assert "currency" in refused(good(currency="USD"))


def test_a_click_id_needs_its_kind_and_the_kind_must_be_known():
    e = model.parse_event(good(touch={"click_id_kind": "gclid", "click_id": "abc"}), now=NOW)
    assert (e.click_id_kind, e.click_id, e.channel) == ("gclid", "abc", "paid_search")
    assert "go together" in refused(good(touch={"click_id": "abc"}))
    assert "go together" in refused(good(touch={"click_id_kind": "gclid"}))
    assert "click_id_kind" in refused(good(touch={"click_id_kind": "cid", "click_id": "abc"}))
    assert "touch" in refused(good(touch=[1]))


@pytest.mark.parametrize("source,medium,click,referrer,expected", [
    (None, None, "gclid", None, "paid_search"),
    (None, None, "msclkid", None, "paid_search"),
    (None, None, "fbclid", None, "paid_social"),
    (None, None, "ttclid", None, "paid_social"),
    ("google", "cpc", None, None, "paid_search"),
    ("facebook", "cpc", None, None, "paid_social"),
    ("tiktok", "paid_social", None, None, "paid_social"),
    ("google", "organic", None, None, "organic_search"),
    ("newsletter", "email", None, None, "email"),
    ("Mailchimp", "Email", None, None, "email"),
    ("linkedin", "social", None, None, "organic_social"),
    ("facebook", None, None, None, "organic_social"),
    ("bing", None, None, None, "organic_search"),
    ("partner-blog", "referral", None, None, "referral"),
    (None, None, None, "www.google.com", "organic_search"),
    (None, None, None, "l.facebook.com", "organic_social"),
    (None, None, None, "news.example.org", "referral"),
    (None, None, None, None, "direct"),
    ("podcast", "audio", None, None, "other"),
])
def test_channel_rules(source, medium, click, referrer, expected):
    assert model.classify_channel(source, medium, click, referrer) == expected


def test_a_paid_signal_beats_a_referrer_and_a_click_id_beats_a_medium():
    assert model.classify_channel("newsletter", "email", "gclid", "www.google.com") == "paid_search"
    assert model.classify_channel("google", "organic", None, "l.facebook.com") == "organic_search"


def test_every_channel_the_classifier_can_return_is_one_the_table_allows():
    sql = (ROOT / "migrations" / "032_tracked_events.sql").read_text(encoding="utf-8")
    for channel in model.CHANNELS:
        assert "'%s'" % channel in sql


def batch(events, key="aah_k"):
    return json.dumps({"write_key": key, "batch": events}).encode()


def test_a_bad_event_does_not_cost_its_neighbours_their_place():
    key, result = model.parse_body(batch([good(), good(event_id="f" * 16, name="Bad Name"), good(event_id="g" * 16, props={"email": "x"}), good(event_id="h" * 16)]), now=NOW)
    assert key == "aah_k"
    assert [e.event_id for e in result.accepted] == ["e" * 16, "h" * 16]
    assert [(r["index"], r["reason"][:12]) for r in result.rejected] == [(1, "name must be"), (2, "property 'em")]


def test_a_repeated_event_id_inside_one_batch_is_refused_once():
    _, result = model.parse_body(batch([good(), good()]), now=NOW)
    assert len(result.accepted) == 1 and "repeated" in result.rejected[0]["reason"]


@pytest.mark.parametrize("body,fragment", [
    (b"not json", "not JSON"), (b"[]", "object"), (b'{"batch": []}', "write_key"), (b'{"write_key": "k"}', "batch"), (b'{"write_key": "k", "batch": []}', "batch"),
    (b'{"write_key": "k", "batch": "x"}', "batch"), (b'{"write_key": 5, "batch": [{}]}', "write_key"), (b"\xff\xfe", "not JSON"),
])
def test_a_body_that_cannot_be_used_is_refused_whole(body, fragment):
    with pytest.raises(model.BatchRefused) as caught:
        model.parse_body(body, now=NOW)
    assert fragment in str(caught.value)


def test_the_size_limits():
    with pytest.raises(model.BatchRefused, match="at most 50"):
        model.parse_body(batch([good(event_id=("%016d" % i)) for i in range(51)]), now=NOW)
    _, result = model.parse_body(batch([good(event_id=("%016d" % i)) for i in range(50)]), now=NOW)
    assert len(result.accepted) == 50
    with pytest.raises(model.BatchRefused, match="bytes"):
        model.parse_body(batch([good(props={"note": "x" * 200, "k": "y" * 200})] * 1) + b" " * (model.MAX_BODY_BYTES + 1), now=NOW)


def test_the_batch_the_browser_sdk_builds_parses_here():
    fixture = ROOT / "sdk" / "contract" / "sample_batch.json"
    # the fixture is dated 2026-12-01 10:00 UTC, so it is judged as of that morning, not as of today
    key, result = model.parse_body(fixture.read_bytes(), now=datetime(2026, 12, 1, 10, 1, tzinfo=timezone.utc))
    assert key == "aah_test_collector_key"
    assert result.rejected == []
    names = [e.name for e in result.accepted]
    assert names == ["identify", "page_view", "add_to_cart", "purchase"]
    purchase = result.accepted[-1]
    assert (purchase.value_minor, purchase.currency, purchase.channel, purchase.click_id_kind, purchase.user_id) == (4999, "USD", "paid_search", "gclid", "user-17")
    assert purchase.page_path == "/lp"
    assert timedelta(0) < datetime(2026, 12, 1, 10, 1, tzinfo=timezone.utc) - purchase.occurred_at < timedelta(minutes=1)


@pytest.mark.parametrize("off", [timedelta(minutes=10), timedelta(hours=-3), timedelta(days=-45)])
def test_a_device_whose_clock_is_wrong_keeps_its_events_at_the_true_time(off):
    device = NOW + off
    body = {"write_key": "k", "sent_at": device.isoformat(), "batch": [good(ts=(device - timedelta(seconds=30)).isoformat())]}
    _, result = model.parse_body(json.dumps(body).encode(), now=NOW)
    assert result.rejected == [] and result.accepted[0].occurred_at == NOW - timedelta(seconds=30), result


@pytest.mark.parametrize("sent_at", ["0001-01-01T00:00:00+00:00", "9999-12-31T23:59:59+00:00", "0001-01-01T00:00:00+14:00", "soon", 7, None])
def test_a_send_time_that_makes_no_sense_never_breaks_the_collector(sent_at):
    body = {"write_key": "k", "sent_at": sent_at, "batch": [good()]}
    _, result = model.parse_body(json.dumps(body).encode(), now=NOW)
    assert len(result.accepted) + len(result.rejected) == 1
