"""The Jira client and sink against the stand-in server: auth, Atlassian Document Format, JQL search paging, transitions, rate limits and lost answers."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.connectors.fake_http import Fault  # noqa: E402
from app.connectors.jira_fake import EMAIL, TOKEN, FakeJira, is_adf, text_of  # noqa: E402
from app.orchestration.errors import ApiError, AuthError, OrchestrationError, OutcomeUnknown, RateLimitedError  # noqa: E402
from app.orchestration.jira import JiraClient, JiraSink, adf  # noqa: E402


@pytest.fixture
def server():
    with FakeJira() as s:
        yield s


def make(server, sleeps=None, **kw):
    return JiraClient(server.url, EMAIL, TOKEN, sleep=(sleeps.append if sleeps is not None else lambda s: None), **kw)


def test_basic_auth_carries_the_email_and_token_and_a_wrong_token_is_an_auth_error_with_jiras_own_words(server):
    assert make(server).myself()["active"] is True
    with pytest.raises(AuthError) as caught:
        JiraClient(server.url, EMAIL, "wrong", sleep=lambda s: None).myself()
    assert caught.value.messages == ["Client must be authenticated to access this resource."]


@pytest.mark.parametrize("url", ["http://acme.atlassian.net", "ftp://acme.atlassian.net", "acme.atlassian.net"])
def test_a_site_url_that_would_send_the_token_in_the_clear_is_refused(url):
    with pytest.raises(ValueError):
        JiraClient(url, EMAIL, TOKEN)


def test_an_email_and_a_token_are_both_required_and_a_project_key_is_checked(server):
    for email, token in (("", TOKEN), (EMAIL, "")):
        with pytest.raises(ValueError):
            JiraClient(server.url, email, token)
    for key in ("ops", 'OPS" OR project = "X', "O", ""):
        with pytest.raises(ValueError):
            JiraSink(make(server), key)


def test_adf_keeps_every_line_and_never_makes_an_empty_text_node():
    text = "Pipeline: web\nStage: tests\n\n\nLast log lines:\nE1\n\nE2\r\nE3\n"
    doc = adf(text)
    assert is_adf(doc)
    assert [p["type"] for p in doc["content"]] == ["paragraph"] * 3
    assert text_of(doc) == "Pipeline: web\nStage: tests\n\nLast log lines:\nE1\n\nE2\nE3"
    assert is_adf(adf("")) and is_adf(adf("\n\n"))


def test_a_create_sends_the_project_type_labels_and_a_document_and_cuts_the_summary_to_one_line_of_255(server):
    client = make(server)
    made = client.create_issue("OPS", "one\ntwo " + "x" * 400, "body", labels=["fp-abc"])
    issue = server.issues[made["id"]]
    assert made["key"] == "OPS-1" and issue["labels"] == ["fp-abc"] and issue["summary"].startswith("one two x") and len(issue["summary"]) == 255
    assert is_adf(issue["description"]) and text_of(issue["description"]) == "body"


def test_a_refused_create_names_the_field(server):
    with pytest.raises(ApiError) as caught:
        make(server).create_issue("NOPE", "t", "b", issue_type="Epic")
    assert caught.value.status == 400
    assert any(m.startswith("project:") for m in caught.value.messages) and any(m.startswith("issuetype:") for m in caught.value.messages)


def test_search_follows_next_page_token_to_the_last_page(server):
    client = make(server)
    ids = [client.create_issue("OPS", "t%d" % i, "b", labels=["many"])["id"] for i in range(7)]
    server.page_cap = 3
    found = [i["id"] for i in client.search('project = "OPS" AND labels = "many" ORDER BY created DESC', ["status"])]
    assert found == ids[::-1]
    pages = [r for r in server.requests if r.path.endswith("/search/jql")]
    assert len(pages) == 3


def test_a_search_that_never_ends_stops_with_an_error(server):
    client = make(server)
    server.faults.extend([Fault(200, {"issues": [], "isLast": False, "nextPageToken": "again"})] * 60)
    with pytest.raises(OrchestrationError, match="did not end"):
        list(client.search('labels = "x"', ["status"]))


def test_a_429_waits_exactly_the_retry_after_and_a_wait_past_the_cap_is_handed_back(server):
    sleeps: list[float] = []
    client = make(server, sleeps)
    server.faults.append(Fault(429, {"errorMessages": ["Rate limit exceeded."]}, {"Retry-After": "7"}))
    assert client.myself()["active"] is True and sleeps == [7.0]
    server.faults.append(Fault(429, {}, {"Retry-After": "3600"}))
    with pytest.raises(RateLimitedError):
        client.myself()
    assert sleeps == [7.0]


def test_a_search_is_retried_after_a_5xx_but_a_create_whose_answer_was_lost_is_never_resent(server):
    client = make(server)
    server.faults.append(Fault(503, {}))
    assert list(client.search('labels = "none"', ["status"])) == []
    server.lose_answers = 1
    with pytest.raises(OutcomeUnknown):
        client.create_issue("OPS", "once", "b")
    assert len(server.issues) == 1
    server.faults.append(Fault(502, {}))
    with pytest.raises(OutcomeUnknown):
        client.create_issue("OPS", "twice", "b")
    assert len(server.issues) == 1


def test_reopen_takes_the_transition_into_the_new_category_first_and_leaves_an_open_issue_alone(server):
    client = make(server)
    sink = JiraSink(client, "OPS")
    ref = sink.create("t", "b", "abc")
    server.set_status(ref, "Done")
    assert sink.is_closed(ref)
    sink.reopen(ref)
    assert server.issues[ref]["status"] == "To Do"
    server.set_status(ref, "In Progress")
    sent = len(server.requests)
    sink.reopen(ref)
    assert server.issues[ref]["status"] == "In Progress" and [r.method for r in server.requests[sent:]] == ["GET"]


def test_reopen_uses_an_in_progress_transition_when_the_workflow_offers_no_way_back_to_to_do_and_says_so_when_there_is_none(server):
    sink = JiraSink(make(server), "OPS")
    ref = sink.create("t", "b", "abc")
    server.set_status(ref, "Done")
    server.workflow["Done"] = ["21"]
    sink.reopen(ref)
    assert server.issues[ref]["status"] == "In Progress"
    server.set_status(ref, "Done")
    server.workflow["Done"] = []
    with pytest.raises(OrchestrationError, match="no transition"):
        sink.reopen(ref)
