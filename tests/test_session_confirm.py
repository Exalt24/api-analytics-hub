"""The "confirm your session" flow (app/session_confirm.py) against the Twilio and Gmail stand-ins."""
from __future__ import annotations

import json
import random
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT))

from app import gmail, sms  # noqa: E402
from app.messaging_inbound import twilio_signature  # noqa: E402
from app.session_confirm import INBOUND_PATH, SessionError, SessionService, make_server  # noqa: E402
from gmail_stand_in import GmailStandIn  # noqa: E402
from sms_stand_in import StandIn  # noqa: E402

SID, TOKEN = "AC" + "0" * 32, "stand-in-auth-token"
PHONE, MAIL = "+639170000001", "pat@example.test"
URL = "https://example.test" + INBOUND_PATH


@pytest.fixture
def twilio():
    stand_in = StandIn(SID, TOKEN).start()
    yield stand_in
    stand_in.stop()


@pytest.fixture
def google():
    stand_in = GmailStandIn().start()
    yield stand_in
    stand_in.stop()


@pytest.fixture
def service(twilio, google):
    creds = gmail.Credentials(google.client_id, google.refresh_token, google.client_secret)
    mail = gmail.GmailClient(creds, api_url=google.base_url, token_url=google.base_url + "/token", sleep=lambda s: None)
    sender = sms.SmsSender(sms.Credentials(SID, TOKEN), "+15005550006", base_url=twilio.base_url, sleep=lambda s: None)
    return SessionService(sender, mail, TOKEN)


def ask(service, session_id="s1", phone=PHONE):
    return service.request_confirmation(session_id, phone, MAIL, "Tuesday 3:00 PM")


def text(service, body, sid="SM1", phone=PHONE, signature=None):
    form = {"From": phone, "Body": body, "MessageSid": sid}
    return service.inbound_text(URL, form, signature or twilio_signature(TOKEN, URL, form))


def test_asking_sends_one_text_and_one_email(service, twilio, google):
    record = ask(service)
    assert (record["status"], record["sms"], record["mail"]) == ("pending", "sent", "sent")
    assert "Reply YES" in twilio.messages[0]["body"] and google.sent[0]["To"] == MAIL
    ask(service)
    assert len(twilio.messages) == 1 and len(google.sent) == 1


@pytest.mark.parametrize("body,status", [("yes", "confirmed"), (" YES! ", "confirmed"), ("No.", "declined")])
def test_a_reply_marks_the_session_and_sends_one_automated_reply(service, twilio, body, status):
    ask(service)
    assert text(service, body).action == status
    assert service.get("s1")["status"] == status and len(twilio.messages) == 2
    assert text(service, body).action == "replayed"
    assert text(service, body, sid="SM2").action == "ignored"
    assert len(twilio.messages) == 2


def test_an_old_redelivered_yes_does_not_confirm_the_next_session(service):
    ask(service)
    text(service, "yes")
    ask(service, "s2")
    assert text(service, "yes").action == "replayed" and service.get("s2")["status"] == "pending"


def test_a_bad_signature_changes_nothing(service, twilio):
    ask(service)
    assert text(service, "yes", signature="forged").status == 403
    assert service.get("s1")["status"] == "pending" and len(twilio.messages) == 1


def test_other_words_are_ignored(service, twilio):
    ask(service)
    for i, body in enumerate(["maybe", "yes please move it", ""]):
        assert text(service, body, sid=f"SM{i}").action == "ignored"
    assert service.get("s1")["status"] == "pending" and len(twilio.messages) == 1


def test_stop_opts_out_and_the_next_ask_goes_by_email_only(service, twilio, google):
    assert text(service, "STOP").action == "opted_out"
    record = ask(service)
    assert (record["sms"], record["mail"]) == ("opted_out", "sent") and twilio.messages == []


def test_one_open_question_per_number(service, twilio):
    ask(service)
    with pytest.raises(SessionError, match="already has a session"):
        ask(service, "s2")
    assert len(twilio.messages) == 1


def test_a_bad_address_stops_the_text_too(service, twilio):
    with pytest.raises(ValueError):
        service.request_confirmation("s1", PHONE, "nope", "Tuesday")
    assert twilio.requests == []


def test_when_nothing_went_out_the_request_can_be_made_again(service, twilio, google):
    twilio.fail_posts, google.faults = ["401"], ["403policy"]
    assert ask(service)["status"] == "not_sent" and service.get("s1") is None
    assert ask(service)["status"] == "pending"


def test_a_lost_answer_keeps_the_session_and_is_reported_unknown(service, twilio, google):
    twilio.fail_posts, google.faults = ["lost"], ["lost"]
    record = ask(service)
    assert (record["sms"], record["mail"], record["status"]) == ("unknown", "unknown", "pending")
    assert len(twilio.messages) == 1 and len(google.sent) == 1


def test_a_failed_automated_reply_still_records_the_answer(service, twilio):
    ask(service)
    twilio.fail_posts = ["401"]
    assert text(service, "yes").action == "confirmed" and service.get("s1")["status"] == "confirmed"


def test_email_replies_are_shown_and_do_not_confirm(service, google):
    record = ask(service)
    google.add_reply(record["thread_id"], MAIL, "yes")
    assert service.email_replies("s1") == [{"from": MAIL, "text": "yes"}]
    assert service.get("s1")["status"] == "pending"


def test_a_reused_id_with_other_details_is_refused(service, twilio):
    ask(service)
    with pytest.raises(SessionError, match="other details"):
        service.request_confirmation("s1", PHONE, MAIL, "Wednesday")
    assert len(twilio.messages) == 1


@pytest.mark.parametrize("seed", range(25))
def test_random_worlds_keep_the_rules(service, twilio, google, seed):
    """Asks, repeats, replies, redeliveries and vendor faults in any order, over shared numbers."""
    rng = random.Random(seed)
    phones = [PHONE, "+639170000002"]
    delivered, settled = [], {}
    for step in range(30):
        twilio.fail_posts = [rng.choice(["401", "lost"])] if rng.random() < 0.2 else []
        google.faults = [rng.choice(["403policy", "lost", "503"])] if rng.random() < 0.2 else []
        if rng.random() < 0.5:
            try:
                ask(service, f"s{rng.randrange(6)}", rng.choice(phones))
            except SessionError:
                pass
        elif delivered and rng.random() < 0.3:
            before = len(twilio.messages)
            text(service, *rng.choice(delivered))
            assert len(twilio.messages) == before, "a redelivery sent a message"
        else:
            message = (rng.choice(["yes", "no", "later"]), f"SM{step}", rng.choice(phones))
            delivered.append(message)
            text(service, *message)
        records = [r for r in (service.get(f"s{i}") for i in range(6)) if r]
        pending = [r["phone"] for r in records if r["status"] == "pending"]
        assert len(pending) == len(set(pending)), "two open questions for one number"
        for r in records:
            if r["status"] != "pending":
                assert settled.setdefault(r["id"], r["status"]) == r["status"], "an answer changed"
        asks = [m for m in twilio.messages if m["body"].startswith("Confirm")]
        assert len(asks) <= len(records), "a session was texted twice"
        assert len(twilio.messages) - len(asks) <= len(settled), "more than one reply to a session"
        assert len(google.sent) <= len(records), "a session was emailed twice"


@pytest.fixture
def http(service):
    server = make_server(service, "svc-token")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield "http://127.0.0.1:%d" % server.server_address[1]
    server.shutdown()
    server.server_close()


def call(url, data=None, headers=None):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers or {}), timeout=10) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()


def test_the_http_routes(service, http, twilio):
    payload = json.dumps({"session_id": "s1", "phone": PHONE, "email": MAIL, "starts": "Tuesday"}).encode()
    auth = {"Authorization": "Bearer svc-token"}
    assert call(http + "/confirm-session", payload)[0] == 401 and twilio.requests == []
    assert call(http + "/confirm-session", b"{", auth)[0] == 400
    assert call(http + "/confirm-session", b"{}", auth)[0] == 400
    assert call(http + "/confirm-session", payload, auth)[0] == 200
    assert call(http + "/sessions/s1")[0] == 401
    assert call(http + "/sessions/nope", headers=auth)[0] == 404
    form = {"From": PHONE, "Body": "HELP", "MessageSid": "SM9"}
    signed = {"X-Twilio-Signature": twilio_signature(TOKEN, http + INBOUND_PATH, form)}
    status, body = call(http + INBOUND_PATH, urllib.parse.urlencode(form).encode(), signed)
    assert status == 200 and "<Message>Reply STOP" in body
    assert call(http + INBOUND_PATH, urllib.parse.urlencode(form).encode())[0] == 403
    assert json.loads(call(http + "/sessions/s1", headers=auth)[1])["status"] == "pending"


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_the_base44_function_run_end_to_end():
    run = subprocess.run([sys.executable, str(ROOT / "scripts" / "session_confirm_demo.py")], capture_output=True, text=True, encoding="utf-8", timeout=90)
    assert run.returncode == 0, run.stdout + run.stderr
    assert "session confirmed, texts sent 2" in run.stdout


def test_a_question_nobody_answered_closes_so_the_number_can_be_asked_again(service, twilio):
    clock = [1_000_000.0]
    service._now = lambda: clock[0]
    ask(service)
    clock[0] += 4 * 24 * 3600
    with pytest.raises(SessionError, match="already has a session"):
        ask(service, "s2")
    clock[0] += 2 * 24 * 3600
    assert ask(service, "s2")["status"] == "pending" and service.get("s1")["status"] == "expired"
    assert len(twilio.messages) == 2


def test_a_yes_that_arrives_long_after_marks_nothing(service, twilio):
    clock = [1_000_000.0]
    service._now = lambda: clock[0]
    ask(service)
    clock[0] += 6 * 24 * 3600
    assert text(service, "yes").action == "ignored"
    assert service.get("s1")["status"] == "expired"


def test_a_request_cut_off_while_sending_says_unknown_when_asked_again_and_is_not_resent(service, twilio):
    clock = [1_000_000.0]
    service._now = lambda: clock[0]
    ask(service)
    service._set("s1", sms="sending", mail="sending")           # as a process stopped between the two leaves it
    assert (ask(service)["sms"], ask(service)["mail"]) == ("sending", "sending")
    clock[0] += 600
    record = ask(service)
    assert (record["sms"], record["mail"], record["status"], len(twilio.messages)) == ("unknown", "unknown", "pending", 1)


def test_an_open_question_is_cancelled_by_hand_and_an_answered_one_is_not(service, http, twilio):
    auth = {"Authorization": "Bearer svc-token"}
    ask(service)
    assert call(http + "/sessions/s1/cancel", b"")[0] == 401
    status, body = call(http + "/sessions/s1/cancel", b"", auth)
    assert (status, json.loads(body)["status"]) == (200, "cancelled")
    assert ask(service, "s2")["status"] == "pending"
    text(service, "yes")
    status, body = call(http + "/sessions/s2/cancel", b"", auth)
    assert (status, json.loads(body)["status"]) == (409, "confirmed")
    assert call(http + "/sessions/nope/cancel", b"", auth)[0] == 404
