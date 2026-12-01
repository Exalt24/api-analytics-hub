"""Inbound Twilio STOP handling and Resend bounce events (app/messaging_inbound.py).

No network, no Postgres, no account. The signature checks are run both ways: a good header is
accepted and every kind of damage is refused. The seeded worlds replay a stream of STOP, START and
redelivered webhooks against a plain dictionary model and compare the list after every step.
"""
from __future__ import annotations

import base64
import json
import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import messaging_inbound as mi  # noqa: E402

TOKEN = "t0ken" + "x" * 27  # built so no whole secret sits in the file
URL = "https://hub.example.test/twilio/inbound"
SECRET = "whsec_" + base64.b64encode(b"resend-test-signing-key-0123456789").decode()
NUMBER = "+639171234567"


def form(body: str, sid: str = "SM1", number: str = NUMBER) -> dict[str, str]:
    return {"From": number, "To": "+15005550006", "Body": body, "MessageSid": sid}


def signed(params: dict[str, str]) -> str:
    return mi.twilio_signature(TOKEN, URL, params)


def inbound(store, params, header=...):
    return mi.handle_twilio_inbound(store, TOKEN, URL, params, signed(params) if header is ... else header, now=lambda: 1000.0)


# ---------------------------------------------------------------- Twilio signature

def test_twilio_signature_matches_the_documented_example():
    # The worked example on Twilio's request-validation page. The value was also produced by the
    # official twilio SDK's RequestValidator.compute_signature, run once in a separate folder.
    params = {"CallSid": "CA1234567890ABCDE", "Caller": "+12349013030", "Digits": "1234", "From": "+12349013030", "To": "+18005551212"}
    assert mi.twilio_signature("12345", "https://mycompany.com/myapp.php?foo=1&bar=2", params) == "0/KCTR6DLpKmkAf8muzZqo1nDgQ="


def test_the_signature_sorts_fields_by_name_whatever_order_they_arrive_in():
    params = {"To": "+1", "Body": "STOP", "From": "+2", "MessageSid": "SM1"}
    assert mi.twilio_signature(TOKEN, URL, params) == mi.twilio_signature(TOKEN, URL, dict(sorted(params.items())))
    assert mi.twilio_signature(TOKEN, URL, params) == mi.twilio_signature(TOKEN, URL, dict(reversed(list(params.items()))))
    manual = "".join(k + params[k] for k in ("Body", "From", "MessageSid", "To"))
    import hashlib, hmac as h
    assert mi.twilio_signature(TOKEN, URL, params) == base64.b64encode(h.new(TOKEN.encode(), (URL + manual).encode(), hashlib.sha1).digest()).decode()


def test_good_signature_is_accepted_and_each_kind_of_damage_is_refused():
    params = form("STOP")
    mi.verify_twilio(TOKEN, URL, params, signed(params))
    for bad in (None, "", "AAAA", signed(params)[:-2] + "xx"):
        with pytest.raises(mi.BadSignature):
            mi.verify_twilio(TOKEN, URL, params, bad)
    with pytest.raises(mi.BadSignature):
        mi.verify_twilio(TOKEN, URL + "x", params, signed(params))          # another URL
    with pytest.raises(mi.BadSignature):
        mi.verify_twilio(TOKEN, URL, {**params, "Body": "START"}, signed(params))   # a changed field
    with pytest.raises(mi.BadSignature):
        mi.verify_twilio("", URL, params, signed(params))                    # no token configured


def test_a_bad_signature_changes_nothing():
    store = mi.SqliteOptOutStore()
    result = inbound(store, form("STOP"), header="forged")
    assert (result.status, result.action) == (403, "rejected")
    assert not store.is_opted_out(NUMBER)


# ---------------------------------------------------------------- keywords

@pytest.mark.parametrize("text", ["STOP", "stop", " Stop ", "stop.", "STOPALL", "unsubscribe", "Cancel", "END", "quit"])
def test_stop_words_are_read_whole_message_any_case(text):
    assert mi.keyword(text) == "stop"


@pytest.mark.parametrize("text", ["please stop texting me", "stop it now", "stopping", "", "ok", "stop stop", "stop all"])
def test_other_text_is_not_a_keyword(text):
    assert mi.keyword(text) is None


def test_start_and_help_words():
    assert [mi.keyword(w) for w in ("START", "yes", "UNSTOP")] == ["start"] * 3
    assert [mi.keyword(w) for w in ("HELP", "info")] == ["help"] * 2


# ---------------------------------------------------------------- the route

def test_stop_opts_out_once_and_a_redelivery_writes_nothing():
    store = mi.SqliteOptOutStore()
    first = inbound(store, form("STOP", sid="SM_a"))
    assert (first.status, first.action) == (200, "opted_out") and store.is_opted_out(NUMBER)
    again = inbound(store, form("STOP", sid="SM_a"))
    assert again.action == "already_opted_out"
    other = inbound(store, form("quit", sid="SM_b"))
    assert other.action == "already_opted_out"


def test_start_opts_back_in_and_a_replayed_start_does_not_undo_a_later_stop():
    store = mi.SqliteOptOutStore()
    inbound(store, form("STOP", sid="s1"))
    assert inbound(store, form("START", sid="s2")).action == "opted_in" and not store.is_opted_out(NUMBER)
    inbound(store, form("STOP", sid="s3"))
    inbound(store, form("START", sid="s2"))                       # Twilio redelivers the old START
    assert store.is_opted_out(NUMBER)


def test_ordinary_text_and_bad_input():
    store = mi.SqliteOptOutStore()
    assert inbound(store, form("what time do you open")).action == "ignored"
    assert inbound(store, form("STOP", number="not-a-number")).status == 400
    assert inbound(store, {k: v for k, v in form("STOP").items() if k != "MessageSid"}).status == 400
    assert inbound(store, form("HELP")).reply.startswith("Reply STOP")
    assert not store.is_opted_out(NUMBER)


# ---------------------------------------------------------------- the sender that checks the list

class FakeSender:
    def __init__(self, error=None):
        self.calls, self.error = [], error

    def send(self, to, body, **kw):
        self.calls.append(to)
        if self.error:
            raise self.error
        return "sent"


class ApiErr(Exception):
    def __init__(self, code):
        self.code = code


def test_an_opted_out_number_is_refused_before_any_request():
    store, inner = mi.SqliteOptOutStore(), FakeSender()
    store.opt_out(NUMBER, source="sms", event_id="e1", at=1.0)
    with pytest.raises(mi.OptedOut):
        mi.GuardedSmsSender(inner, store).send(NUMBER, "hi")
    assert inner.calls == []
    assert mi.GuardedSmsSender(inner, store).send("+639170000000", "hi") == "sent"


def test_twilio_21610_teaches_the_list_when_the_webhook_was_missed():
    store = mi.SqliteOptOutStore()
    inner = FakeSender(error=ApiErr(21610))
    with pytest.raises(mi.OptedOut):
        mi.GuardedSmsSender(inner, store, now=lambda: 5.0).send(NUMBER, "hi")
    assert store.is_opted_out(NUMBER)
    inner.calls.clear()
    with pytest.raises(mi.OptedOut):
        mi.GuardedSmsSender(inner, store).send(NUMBER, "again")
    assert inner.calls == []                                       # the second try never reaches the vendor


def test_another_vendor_error_is_not_an_opt_out():
    store = FakeStore = mi.SqliteOptOutStore()
    with pytest.raises(ApiErr):
        mi.GuardedSmsSender(FakeSender(error=ApiErr(30007)), store).send(NUMBER, "hi")
    assert not FakeStore.is_opted_out(NUMBER)


# ---------------------------------------------------------------- Resend

def resend_headers(body: bytes, *, msg_id="msg_1", stamp=1000, secret=SECRET):
    return {"svix-id": msg_id, "svix-timestamp": str(stamp), "svix-signature": mi.resend_signature(secret, msg_id, str(stamp), body)}


def event(kind="email.bounced", to=("Ana@Example.com",)):
    return json.dumps({"type": kind, "data": {"to": list(to)}}).encode()


def test_resend_good_signature_accepted_and_damage_refused():
    body = event()
    mi.verify_resend(SECRET, resend_headers(body), body, now=lambda: 1000.0)
    cases = {
        "body": (resend_headers(body), body + b" "),
        "id": ({**resend_headers(body), "svix-id": "msg_2"}, body),
        "other secret": (resend_headers(body, secret="whsec_" + base64.b64encode(b"another-key-another-key-0000").decode()), body),
        "no header": ({k: v for k, v in resend_headers(body).items() if k != "svix-signature"}, body),
        "stale": (resend_headers(body, stamp=1000 - 301), body),
        "future": (resend_headers(body, stamp=1000 + 301), body),
        "not a number": ({**resend_headers(body), "svix-timestamp": "soon"}, body),
    }
    for name, (headers, sent) in cases.items():
        with pytest.raises(mi.BadSignature):
            mi.verify_resend(SECRET, headers, sent, now=lambda: 1000.0)
        assert name


def test_resend_accepts_a_rotated_secret_listed_second_and_edge_of_the_window():
    body = event()
    good = resend_headers(body, stamp=1000 - 300)["svix-signature"]
    headers = {**resend_headers(body, stamp=1000 - 300), "svix-signature": "v1,AAAAAAAA " + good}
    mi.verify_resend(SECRET, headers, body, now=lambda: 1000.0)


def test_resend_bounce_suppresses_once_per_event_and_other_events_are_ignored():
    store = mi.SqliteOptOutStore()
    body = event()
    assert mi.handle_resend_event(store, SECRET, resend_headers(body), body, now=lambda: 1000.0).action == "opted_out"
    assert store.is_opted_out("ana@example.com")                     # stored lower case
    assert mi.handle_resend_event(store, SECRET, resend_headers(body), body, now=lambda: 1000.0).action == "replayed"
    delivered = event("email.delivered", ("bo@example.com",))
    assert mi.handle_resend_event(store, SECRET, resend_headers(delivered, msg_id="m2"), delivered, now=lambda: 1000.0).action == "ignored"
    assert not store.is_opted_out("bo@example.com")


def test_a_spam_complaint_suppresses_too():
    store = mi.SqliteOptOutStore()
    body = event("email.complained", ("cy@example.com", "dee@example.com"))
    assert mi.handle_resend_event(store, SECRET, resend_headers(body), body, now=lambda: 1000.0).action == "opted_out"
    assert store.is_opted_out("cy@example.com") and store.is_opted_out("dee@example.com")


def test_resend_forged_or_malformed_changes_nothing():
    store = mi.SqliteOptOutStore()
    body = event()
    assert mi.handle_resend_event(store, SECRET, {**resend_headers(body), "svix-id": "x"}, body, now=lambda: 1000.0).status == 403
    junk = b"{not json"
    assert mi.handle_resend_event(store, SECRET, resend_headers(junk), junk, now=lambda: 1000.0).status == 400
    listy = b"[1]"
    assert mi.handle_resend_event(store, SECRET, resend_headers(listy), listy, now=lambda: 1000.0).status == 400
    assert not store.is_opted_out("ana@example.com")


# ---------------------------------------------------------------- seeded worlds

@pytest.mark.parametrize("seed", range(40))
def test_the_list_always_matches_a_plain_model_under_redelivery_and_forgery(seed):
    rng = random.Random(seed)
    store, model, seen = mi.SqliteOptOutStore(), {}, set()
    numbers = ["+63917000000%d" % i for i in range(4)]
    for step in range(120):
        number, word = rng.choice(numbers), rng.choice(["STOP", "stop", "START", "HELP", "hello", "Quit", "yes"])
        sid = f"SM{rng.randrange(60)}"                              # few ids, so redeliveries are common
        params = form(word, sid=sid, number=number)
        if rng.random() < 0.15:                                      # a forged request
            assert inbound(store, params, header="forged").status == 403
        else:
            inbound(store, params)
            kind = mi.keyword(word)
            if sid not in seen and kind in ("stop", "start"):
                seen.add(sid)
                model[number] = kind == "stop"
            elif kind in ("stop", "start"):
                pass
        for n in numbers:
            assert store.is_opted_out(n) == model.get(n, False), (seed, step, n)
