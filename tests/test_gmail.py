"""app/gmail.py against the stand-in in tests/gmail_stand_in.py. No Google account and no network."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import gmail  # noqa: E402
from gmail_stand_in import GmailStandIn  # noqa: E402


@pytest.fixture
def server():
    stand_in = GmailStandIn().start()
    yield stand_in
    stand_in.stop()


@pytest.fixture
def sleeps():
    return []


@pytest.fixture
def client(server, sleeps):
    creds = gmail.Credentials(server.client_id, server.refresh_token, server.client_secret)
    return gmail.GmailClient(creds, api_url=server.base_url, token_url=server.base_url + "/token", sleep=sleeps.append, timeout=5)


def sends(server):
    return sum(r.endswith("/messages/send") for r in server.requests)


def test_send_builds_the_message_and_returns_ids(client, server):
    sent = client.send("pat@example.test", "Confirm your session", "Tuesday at 3, café")
    assert sent.thread_id == "t" + sent.id
    message = server.sent[0]
    assert (message["To"], message["Subject"]) == ("pat@example.test", "Confirm your session")
    assert message.get_content().strip() == "Tuesday at 3, café"


@pytest.mark.parametrize("to,subject,text", [
    ("not-an-address", "s", "t"), ("a@b.test, c@d.test", "s", "t"), ("a@b.test", "s\r\nBcc: x@y.test", "t"), ("a@b.test", "", "t"), ("a@b.test", "s", "  "),
])
def test_bad_input_is_refused_before_any_request(client, server, to, subject, text):
    with pytest.raises(gmail.InvalidRequest):
        client.send(to, subject, text)
    assert server.requests == []


def test_the_token_is_reused_and_refreshed_once_after_a_401(client, server):
    client.list_messages()
    client.list_messages()
    assert server.tokens == 1
    server.faults = ["401"]
    client.list_messages()
    assert server.tokens == 2
    server.faults = ["401", "401"]
    with pytest.raises(gmail.AuthError):
        client.list_messages()


def test_a_refused_refresh_token_is_an_auth_error_without_the_secret(client, server):
    server.token_refused = True
    with pytest.raises(gmail.AuthError) as caught:
        client.send("pat@example.test", "s", "t")
    assert "invalid_grant" in str(caught.value) and server.refresh_token not in str(caught.value)
    assert sends(server) == 0


@pytest.mark.parametrize("fault", ["429", "403rate"])
def test_a_rate_limited_send_is_retried_with_backoff(client, server, sleeps, fault):
    server.faults = [fault, fault]
    client.send("pat@example.test", "s", "t")
    assert sleeps == [1.0, 2.0] and len(server.sent) == 1


def test_rate_limit_retries_are_bounded(client, server, sleeps):
    server.faults = ["429"] * 9
    with pytest.raises(gmail.RateLimited):
        client.send("pat@example.test", "s", "t")
    assert sends(server) == 4 and server.sent == []


def test_a_403_that_is_not_a_rate_limit_is_not_retried(client, server, sleeps):
    server.faults = ["403policy"]
    with pytest.raises(gmail.ApiError) as caught:
        client.send("pat@example.test", "s", "t")
    assert (caught.value.status, caught.value.reason) == (403, "domainPolicy") and sleeps == []


@pytest.mark.parametrize("fault", ["503", "lost", "malformed", "slow"])
def test_a_send_that_may_have_gone_is_never_repeated(client, server, fault):
    client.timeout = 0.2 if fault == "slow" else 5
    client.list_messages()
    server.faults = [fault]
    with pytest.raises(gmail.SendOutcomeUnknown):
        client.send("pat@example.test", "s", "t")
    assert sends(server) == 1


@pytest.mark.parametrize("fault", ["503", "lost"])
def test_a_read_is_retried(client, server, sleeps, fault):
    server.faults = [fault]
    assert client.list_messages() == [] and sleeps == [1.0]


def test_a_read_that_keeps_failing_gives_up(client, server):
    server.faults = ["503"] * 9
    with pytest.raises(gmail.ApiError):
        client.list_messages()


def test_a_malformed_read_is_reported(client, server):
    server.faults = ["malformed"]
    with pytest.raises(gmail.BadReply):
        client.list_messages()


def test_nothing_listening_is_a_network_error(sleeps):
    closed = GmailStandIn().start()
    url = closed.base_url
    closed.stop()
    client = gmail.GmailClient(gmail.Credentials("c", "r"), api_url=url, token_url=url + "/token", sleep=sleeps.append)
    with pytest.raises(gmail.NetworkError):
        client.list_messages()


def test_list_follows_pages_and_stops_at_the_limit(client, server):
    for i in range(5):
        server.add_reply("t1", "pat@example.test", f"note {i}")
    assert [m["id"] for m in client.list_messages()] == ["m0001", "m0002", "m0003", "m0004", "m0005"]
    assert len(client.list_messages(limit=3)) == 3
    assert [m["id"] for m in client.list_messages("note 4")] == ["m0005"]


def test_replies_leave_out_what_we_sent_and_read_the_plain_part(client, server):
    sent = client.send("pat@example.test", "Confirm your session", "Please confirm")
    server.add_reply(sent.thread_id, "Pat <pat@example.test>", "yes, see you", multipart=True)
    replies = client.replies(sent.thread_id)
    assert [(m.sender, m.text) for m in replies] == [("Pat <pat@example.test>", "yes, see you")]
    assert client.get_message(replies[0].id).subject == "Re: Confirm your session"


def test_an_unknown_message_is_a_404_and_a_crafted_id_is_refused(client, server):
    with pytest.raises(gmail.ApiError) as caught:
        client.get_message("m9999")
    assert caught.value.status == 404
    with pytest.raises(gmail.InvalidRequest):
        client.get_message("../threads/1")


def test_missing_settings_name_the_variables():
    with pytest.raises(gmail.ConfigError, match="GMAIL_CLIENT_ID, GMAIL_REFRESH_TOKEN"):
        gmail.Credentials.from_env({})
