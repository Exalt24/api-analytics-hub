"""The Linear client and sink against the stand-in server in app/connectors/linear_fake.py (written from docs/vendor-contract/linear and the schema saved beside it).

What is pinned here, each by a test a mutation guard in tests/mutation_check_orchestration.py breaks the code under:
  * the personal key goes in the Authorization header with no "Bearer", and a key that already says Bearer is refused before any request;
  * a 401 is an AuthError and is not retried; a schema error (400) and a not found (200 with `errors`) carry the vendor's code and message and are not retried;
  * a 2xx answer whose body carries `errors`, or a mutation that does not say success, is an error, never a success;
  * a 429, or a RATELIMITED code in a 400 or a 200 body, waits exactly the Retry-After; the budget headers are obeyed (remaining 0 waits for the reset, a reset past the cap is handed back);
  * a mutation that creates something is never resent after a lost answer (OutcomeUnknown), a query and a state change are;
  * a list is paged with the cursor passed back, and a cursor that never ends is stopped; the reopen state is the team's first unstarted status.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.connectors.fake_http import Fault  # noqa: E402
from app.connectors.linear_fake import FakeLinear, KEY  # noqa: E402
from app.orchestration import linear as linear_module  # noqa: E402
from app.orchestration.errors import ApiError, AuthError, OrchestrationError, OutcomeUnknown, RateLimitedError  # noqa: E402
from app.orchestration.linear import LinearApiError, LinearClient, LinearSink, MAX_PAGES, PAGE  # noqa: E402

RATELIMITED_BODY = {"errors": [{"message": "Rate limit exceeded", "extensions": {"code": "RATELIMITED"}}]}


def make(server: FakeLinear, **kw):
    slept: list[float] = []
    client = LinearClient(kw.pop("key", KEY), server.url + "/graphql", sleep=slept.append, **kw)
    return client, slept


def test_the_key_is_sent_as_it_is_with_no_bearer_and_the_viewer_is_read():
    with FakeLinear() as server:
        client, _ = make(server)
        assert client.viewer()["organization"]["urlKey"] == "stand-in-lab"
        sent = server.requests[0]
        assert sent.headers["authorization"] == KEY and sent.method == "POST" and sent.path == "/graphql"
        assert b'"query"' in sent.body


def test_a_key_that_already_says_bearer_is_refused_before_any_request_is_made():
    with FakeLinear() as server:
        with pytest.raises(ValueError):
            make(server, key="Bearer " + KEY)
        assert server.requests == []


def test_a_wrong_key_is_an_auth_error_and_is_not_retried():
    with FakeLinear() as server:
        client, slept = make(server, key="lin_api_wrong")
        with pytest.raises(AuthError) as err:
            client.viewer()
        assert err.value.status == 401 and "not authenticated" in err.value.messages[0]
        assert len(server.requests) == 1 and slept == []


def test_a_schema_error_carries_the_vendors_code_and_is_not_retried():
    with FakeLinear() as server:
        client, slept = make(server)
        with pytest.raises(LinearApiError) as err:
            client.gql("query Nope { nope }")
        assert err.value.status == 400 and err.value.codes == ["GRAPHQL_VALIDATION_FAILED"] and not err.value.retryable
        assert len(server.requests) == 1 and slept == []


def test_a_thing_that_does_not_exist_is_an_error_even_though_the_status_is_200():
    with FakeLinear() as server:
        client, _ = make(server)
        with pytest.raises(LinearApiError) as err:
            client.get_issue("ORC-404")
        assert err.value.not_found and err.value.codes == ["INPUT_ERROR"]


def test_an_answer_with_no_data_object_is_an_error():
    with FakeLinear() as server:
        client, _ = make(server)
        server.faults.append(Fault(200, {"nothing": 1}))
        with pytest.raises(ApiError):
            client.viewer()


def test_a_mutation_that_does_not_report_success_is_an_error():
    with FakeLinear() as server:
        client, _ = make(server)
        server.faults.append(Fault(200, {"data": {"issueDelete": {"success": False}}}))
        with pytest.raises(ApiError) as err:
            client.delete_issue("x")
        assert "did not report success" in err.value.messages[0]


def test_create_label_issue_comment_state_and_delete_are_read_back_from_the_server():
    with FakeLinear() as server:
        client, _ = make(server)
        label = client.create_label("team-1", "fp-abc")
        issue = client.create_issue("team-1", "[fp-abc] boom", "log tail", [label])
        assert issue["state"]["type"] == "backlog" and server.issues[issue["id"]]["labelIds"] == [label]
        client.add_comment(issue["id"], "again in run 9")
        assert [c["body"] for c in server.comments[issue["id"]]] == ["again in run 9"]
        done = server.state_named("Done")["id"]
        assert client.update_issue(issue["id"], stateId=done)["state"]["type"] == "completed"
        assert server.is_closed(issue["id"])
        assert [i["id"] for i in client.iter_issues_with_label("team-1", "fp-abc")] == [issue["id"]]
        client.delete_issue(issue["id"])
        assert issue["id"] not in server.issues


# ---------------------------------------------------------------- limits

def test_a_429_waits_exactly_the_retry_after_and_then_succeeds():
    with FakeLinear() as server:
        server.faults.append(Fault(429, RATELIMITED_BODY, {"Retry-After": "7"}))
        client, slept = make(server)
        assert client.viewer()["id"] == "user-1"
        assert slept == [7.0] and len(server.requests) == 2


@pytest.mark.parametrize("status", [400, 200])
def test_a_ratelimited_code_in_the_body_is_a_rate_limit_whatever_the_status(status):
    with FakeLinear() as server:
        server.faults.append(Fault(status, RATELIMITED_BODY, {"Retry-After": "3"}))
        client, slept = make(server)
        assert client.viewer()["id"] == "user-1"
        assert slept == [3.0]


def test_a_429_without_retry_after_uses_the_documented_default_and_never_zero():
    with FakeLinear() as server:
        server.faults.append(Fault(429, RATELIMITED_BODY))
        client, slept = make(server)
        client.viewer()
        assert slept == [1.0]


def test_a_wait_longer_than_the_cap_is_handed_back_without_sleeping():
    with FakeLinear() as server:
        server.faults.append(Fault(429, RATELIMITED_BODY, {"Retry-After": "600"}))
        client, slept = make(server, max_wait=60.0)
        with pytest.raises(RateLimitedError) as err:
            client.viewer()
        assert err.value.retry_after == 600.0 and slept == [] and len(server.requests) == 1


def test_the_retries_run_out_instead_of_waiting_for_ever():
    with FakeLinear() as server:
        server.faults.extend(Fault(429, RATELIMITED_BODY, {"Retry-After": "1"}) for _ in range(10))
        client, slept = make(server, max_retries=2)
        with pytest.raises(RateLimitedError):
            client.viewer()
        assert len(server.requests) == 3 and slept == [1.0, 1.0]


def test_a_real_quota_is_answered_429_with_retry_after_and_the_client_waits_it_out():
    with FakeLinear(quota=2, retry_after=11) as server:
        client, slept = make(server, max_retries=1)
        client.viewer()
        client.viewer()
        with pytest.raises(RateLimitedError) as err:
            client.viewer()
        assert err.value.retry_after == 11.0 and slept == [11.0]


def test_a_spent_budget_in_the_headers_is_waited_out_before_the_next_request():
    with FakeLinear() as server:
        client, slept = make(server, clock=lambda: 1_000.0)
        server.force_budget = (0, 1_005_000)  # epoch milliseconds: five seconds after the client's clock
        client.viewer()
        assert slept == []
        client.viewer()
        assert slept == [5.0]
        server.force_budget = None  # the answer to the second call still said "spent", so one more wait is owed, and then the headers say there is room again
        client.viewer()
        assert slept == [5.0, 5.0]
        client.viewer()
        assert slept == [5.0, 5.0], "the headers decide each time: once they say there is room nothing is waited for"


def test_a_budget_with_something_left_or_a_reset_in_the_past_is_not_waited_for():
    with FakeLinear() as server:
        client, slept = make(server, clock=lambda: 1_000.0)
        server.force_budget = (3, 1_500_000)
        client.viewer()
        client.viewer()
        server.force_budget = (0, 900_000)
        client.viewer()
        client.viewer()
        assert slept == []


def test_a_spent_budget_that_resets_later_than_the_cap_is_handed_back_not_slept():
    with FakeLinear() as server:
        client, slept = make(server, clock=lambda: 1_000.0, max_wait=60.0)
        server.force_budget = (0, 1_000_000 + 3_600_000)
        client.viewer()
        with pytest.raises(RateLimitedError) as err:
            client.viewer()
        assert err.value.retry_after > 60 and slept == []
        assert len(server.requests) == 1


def test_the_complexity_budget_is_obeyed_like_the_request_budget():
    with FakeLinear() as server:
        client, slept = make(server, clock=lambda: 50.0)
        client.viewer()
        client.budget["complexity"] = (0, 50_000 + 2_000)
        client.viewer()
        assert slept == [2.0]


def test_every_query_this_client_sends_asks_for_a_page_no_bigger_than_the_documented_default():
    """Linear's complexity points multiply by the page size (default 50) and one query is capped at 10,000: nothing here asks for more than 50."""
    sources = [v for k, v in vars(linear_module).items() if k.isupper() and isinstance(v, str) and v.lstrip().startswith(("query", "mutation"))]
    assert len(sources) >= 10
    for text in sources:
        for number in re.findall(r"first:\s*(\d+)", text):
            assert int(number) <= PAGE, text


# ---------------------------------------------------------------- lost answers

def test_a_create_whose_answer_was_lost_is_not_resent_and_raises_outcome_unknown():
    with FakeLinear() as server:
        client, slept = make(server)
        server.lose_answers = 1
        with pytest.raises(OutcomeUnknown):
            client.create_issue("team-1", "boom", "x")
        assert len(server.issues) == 1, "the create was applied once and never sent again"
        assert slept == [] and len([r for r in server.requests if b"CreateIssue" in r.body]) == 1


def test_a_comment_whose_answer_was_lost_is_not_resent_either():
    with FakeLinear() as server:
        client, _ = make(server)
        issue = client.create_issue("team-1", "boom", "x")
        server.lose_answers = 1
        with pytest.raises(OutcomeUnknown):
            client.add_comment(issue["id"], "again")
        assert len(server.comments[issue["id"]]) == 1


def test_a_5xx_on_a_create_is_outcome_unknown_and_on_a_query_it_is_retried():
    with FakeLinear() as server:
        client, slept = make(server)
        server.faults.append(Fault(502, {}))
        with pytest.raises(OutcomeUnknown):
            client.create_issue("team-1", "boom", "x")
        server.faults.append(Fault(502, {}))
        assert client.viewer()["id"] == "user-1" and slept == [0.5]


def test_a_dropped_query_is_retried_with_a_doubling_wait_and_a_dropped_state_change_too():
    with FakeLinear() as server:
        client, slept = make(server)
        issue = client.create_issue("team-1", "boom", "x")
        server.faults.extend([Fault(0, drop=True), Fault(0, drop=True)])
        assert client.get_issue(issue["id"])["id"] == issue["id"]
        assert slept == [0.5, 1.0]
        server.faults.append(Fault(0, drop=True))
        client.update_issue(issue["id"], stateId=server.state_named("Todo")["id"])
        assert server.issues[issue["id"]]["stateId"] == server.state_named("Todo")["id"]


# ---------------------------------------------------------------- paging and the sink

def test_a_label_search_is_paged_with_the_cursor_passed_back():
    with FakeLinear() as server:
        client, _ = make(server)
        label = client.create_label("team-1", "fp-many")
        ids = [client.create_issue("team-1", "t%d" % i, "x", [label])["id"] for i in range(120)]
        found = [i["id"] for i in client.iter_issues_with_label("team-1", "fp-many")]
        assert found == ids
        pages = [r for r in server.requests if b"FindIssues" in r.body]
        assert len(pages) == 3 and b'"after": null' in pages[0].body.replace(b'":null', b'": null') and b'"c50"' in pages[1].body and b'"c100"' in pages[2].body


def test_a_cursor_that_never_ends_is_stopped():
    class Endless(FakeLinear):
        """Says there is another page for 3 times the guard, then stops, so a client with no guard reads too many pages and fails the count instead of looping for ever."""

        def op_FindIssues(self, v):
            self.pages = getattr(self, "pages", 0) + 1
            return 200, {"issues": {"nodes": [], "pageInfo": {"hasNextPage": self.pages < 3 * MAX_PAGES, "endCursor": "c1"}}}

    with Endless() as server:
        client, _ = make(server)
        assert list(client.iter_issues_with_label("team-1", "fp-x")) == []
        assert len([r for r in server.requests if b"FindIssues" in r.body]) == MAX_PAGES


def test_the_sink_finds_a_ticket_by_its_label_and_says_whether_it_is_closed():
    with FakeLinear() as server:
        client, _ = make(server)
        sink = LinearSink(client, "team-1")
        assert sink.find("abc123") is None
        ref = sink.create("[fp-abc123] boom", "body", "abc123")
        assert sink.find("abc123") == (ref, False)
        server.human_sets_state(ref, "Canceled")
        assert sink.find("abc123") == (ref, True) and sink.is_closed(ref)


def test_a_label_is_made_once_and_found_again_and_each_team_name_is_its_own():
    with FakeLinear() as server:
        client, _ = make(server)
        sink = LinearSink(client, "team-1")
        sink.create("[fp-a] 1", "x", "a")
        sink.create("[fp-a] 2", "x", "a")
        sink.create("[fp-b] 3", "x", "b")
        assert sorted(label["name"] for label in server.labels.values()) == ["fp-a", "fp-b"]


def test_the_title_can_be_edited_by_a_person_and_the_label_still_finds_the_issue():
    with FakeLinear() as server:
        client, _ = make(server)
        sink = LinearSink(client, "team-1")
        ref = sink.create("[fp-abc] boom", "x", "abc")
        server.issues[ref]["title"] = "someone renamed this"
        assert sink.find("abc") == (ref, False)


def test_reopen_goes_to_the_teams_first_unstarted_status_and_the_states_are_read_once():
    with FakeLinear() as server:
        client, _ = make(server)
        sink = LinearSink(client, "team-1")
        a, b = sink.create("[fp-a] 1", "x", "a"), sink.create("[fp-b] 2", "x", "b")
        for ref in (a, b):
            server.human_sets_state(ref, "Done")
            sink.reopen(ref)
            assert server.issues[ref]["stateId"] == server.state_named("Todo")["id"]
        assert len([r for r in server.requests if b"TeamStates" in r.body]) == 1


def test_reopen_falls_back_to_started_then_backlog_and_a_team_with_none_raises():
    with FakeLinear() as server:
        client, _ = make(server)
        server.states = [s for s in server.states if s["type"] != "unstarted"]
        sink = LinearSink(client, "team-1")
        ref = sink.create("[fp-a] 1", "x", "a")
        server.human_sets_state(ref, "Done")
        sink.reopen(ref)
        assert server.issues[ref]["stateId"] == server.state_named("In Progress")["id"]
        server.states = [s for s in server.states if s["type"] not in ("started", "backlog")]
        server.human_sets_state(ref, "Done")
        with pytest.raises(OrchestrationError):
            LinearSink(client, "team-1").reopen(ref)


def test_a_webhook_is_created_with_the_secret_we_chose_and_deleted():
    with FakeLinear(allow_loopback=False) as server:
        client, _ = make(server)
        with pytest.raises(LinearApiError):
            client.create_webhook("http://127.0.0.1:9/hooks/linear/h1", "team-1", "s3cret")
        hook = client.create_webhook("https://example.test/hooks/linear/h1", "team-1", "s3cret", ["Issue", "Comment"])
        assert server.webhooks[hook]["secret"] == "s3cret" and server.webhooks[hook]["resourceTypes"] == ["Issue", "Comment"]
        client.delete_webhook(hook)
        assert server.webhooks == {}
