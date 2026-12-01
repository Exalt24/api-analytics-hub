"""The Asana client and the shared request loop, against the stand-in server in app/connectors/asana_fake.py (written from docs/vendor-contract/asana).

What is pinned here, each by a test a mutation guard in tests/mutation_check_orchestration.py breaks the code under:
  * every call carries the bearer token and a wrong one is an AuthError, never a retry;
  * a 429 waits exactly the Retry-After the vendor sent, never a guessed minute, and a wait past the cap is handed back without sleeping;
  * a rejected request still counts against the quota (the stand-in does the counting), which is why the client never retries early;
  * a create is never resent after a 5xx or a dropped answer (OutcomeUnknown), while a read is;
  * a list is paged with limit clamped to 100 and the offset passed back as returned, and a next_page that never ends is stopped.
"""
from __future__ import annotations

import random
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.connectors.asana_fake import FakeAsana, TOKEN  # noqa: E402
from app.connectors.fake_http import Fault  # noqa: E402
from app.orchestration import http as orch_http  # noqa: E402
from app.orchestration.asana import AsanaClient, MAX_PAGE  # noqa: E402
from app.orchestration.errors import ApiError, AuthError, OutcomeUnknown, RateLimitedError  # noqa: E402


def make(server: FakeAsana, **kw):
    slept: list[float] = []
    client = AsanaClient(kw.pop("token", TOKEN), server.url, sleep=slept.append, **kw)
    return client, slept


def test_me_create_comment_set_field_and_read_back():
    with FakeAsana() as server:
        project = server.add_project("P1")
        client, _ = make(server)
        assert client.me()["name"] == "Stand-in User"
        task = client.create_task("Pipeline failed", project_gid=project, notes="log tail", custom_fields={"555": "x"})
        assert task["name"] == "Pipeline failed" and task["completed"] is False
        client.add_comment(task["gid"], "again in run 9")
        client.set_custom_field(task["gid"], "555", "y")
        client.update_task(task["gid"], completed=True)
        assert server.tasks[task["gid"]]["custom_fields"] == {"555": "y"}
        assert [s["text"] for s in server.stories[task["gid"]]] == ["again in run 9"]
        assert client.get_task(task["gid"])["completed"] is True
        sent = [r for r in server.requests if r.method == "POST" and r.path == "/tasks"][0]
        assert sent.headers["authorization"] == "Bearer " + TOKEN
        assert b'"data"' in sent.body and b'"projects"' in sent.body


def test_a_task_needs_a_project_or_a_workspace_before_any_request_is_made():
    with FakeAsana() as server:
        client, _ = make(server)
        with pytest.raises(ValueError):
            client.create_task("no home")
        assert server.requests == []


def test_a_wrong_token_is_an_auth_error_and_is_not_retried():
    with FakeAsana() as server:
        client, slept = make(server, token="wrong")
        with pytest.raises(AuthError) as err:
            client.me()
        assert err.value.status == 401 and "Not Authorized" in err.value.messages
        assert len(server.requests) == 1 and slept == []


def test_a_bad_request_carries_the_vendors_message_and_is_not_retried():
    with FakeAsana() as server:
        client, slept = make(server)
        with pytest.raises(ApiError) as err:
            client._data("POST", "/tasks", data={"name": "x"})
        assert err.value.status == 400 and err.value.messages == ["workspace: Missing input"] and not err.value.retryable
        assert len(server.requests) == 1 and slept == []


def test_a_429_waits_exactly_the_retry_after_and_then_succeeds():
    with FakeAsana() as server:
        server.faults.append(Fault(429, {"errors": [{"message": "slow down"}]}, {"Retry-After": "7"}))
        client, slept = make(server)
        assert client.me()["gid"] == "1"
        assert slept == [7.0] and len(server.requests) == 2


def test_a_429_without_retry_after_waits_the_documented_default_of_one_second():
    with FakeAsana() as server:
        server.faults.append(Fault(429, {"errors": [{"message": "slow down"}]}))
        client, slept = make(server)
        client.me()
        assert slept == [1.0]


def test_a_wait_longer_than_the_cap_is_handed_back_and_never_slept():
    with FakeAsana() as server:
        server.faults.append(Fault(429, {"errors": [{"message": "slow down"}]}, {"Retry-After": "300"}))
        client, slept = make(server, max_wait=60.0)
        with pytest.raises(RateLimitedError) as err:
            client.me()
        assert err.value.retry_after == 300.0 and slept == [] and len(server.requests) == 1


def test_retries_run_out_as_a_rate_limited_error_with_one_sleep_per_retry():
    with FakeAsana() as server:
        for _ in range(10):
            server.faults.append(Fault(429, {"errors": [{"message": "slow down"}]}, {"Retry-After": "2"}))
        client, slept = make(server, max_retries=3)
        with pytest.raises(RateLimitedError):
            client.me()
        assert len(server.requests) == 4 and slept == [2.0, 2.0, 2.0]


def test_the_stand_in_counts_a_rejected_request_against_the_quota_so_an_early_retry_is_punished():
    with FakeAsana(quota=3, window=60.0, retry_after=5) as server:
        client, slept = make(server, max_retries=0)
        for _ in range(3):
            client.me()
        for _ in range(4):
            with pytest.raises(RateLimitedError):
                client.me()
        assert len(server._stamps) == 7


def test_a_create_is_not_resent_after_a_5xx_but_a_read_is():
    with FakeAsana() as server:
        project = server.add_project("P1")
        client, slept = make(server)
        server.faults.append(Fault(503, {"errors": [{"message": "Server Error"}]}))
        with pytest.raises(OutcomeUnknown):
            client.create_task("x", project_gid=project)
        assert sum(1 for r in server.requests if r.method == "POST") == 1 and slept == []
        server.faults.append(Fault(503, {"errors": [{"message": "Server Error"}]}))
        assert client.me()["gid"] == "1"
        assert slept == [0.5]


def test_a_create_whose_answer_was_lost_is_unknown_and_the_task_exists():
    with FakeAsana() as server:
        project = server.add_project("P1")
        client, _ = make(server)
        server.lose_answers = 1
        with pytest.raises(OutcomeUnknown):
            client.create_task("lost answer", project_gid=project)
        assert [t["name"] for t in server.tasks.values()] == ["lost answer"]


def test_a_dropped_read_is_retried_with_a_doubling_wait():
    with FakeAsana() as server:
        server.faults.extend([Fault(0, drop=True), Fault(0, drop=True)])
        client, slept = make(server)
        assert client.me()["gid"] == "1"
        assert slept == [0.5, 1.0]


def test_listing_pages_with_limit_clamped_to_100_and_returns_every_task_once():
    with FakeAsana() as server:
        project = server.add_project("P1")
        client, _ = make(server)
        for i in range(250):
            client.create_task("t%03d" % i, project_gid=project)
        before = len(server.requests)
        got = client.list_project_tasks(project, limit=5000)
        assert [t["name"] for t in got] == ["t%03d" % i for i in range(250)]
        pages = [r for r in server.requests[before:] if r.path.endswith("/tasks")]
        assert len(pages) == 3 and all(r.query["limit"] == str(MAX_PAGE) for r in pages)
        assert "offset" not in pages[0].query and pages[1].query["offset"] == "o100" and pages[2].query["offset"] == "o200"


def test_listing_asks_only_for_the_fields_it_was_given():
    with FakeAsana() as server:
        project = server.add_project("P1")
        client, _ = make(server)
        client.create_task("t", project_gid=project)
        client.list_project_tasks(project, "name,completed")
        assert server.requests[-1].query["opt_fields"] == "name,completed"


def test_a_next_page_that_never_ends_is_stopped():
    with FakeAsana() as server:
        project = server.add_project("P1")
        client, _ = make(server)
        client.create_task("t", project_gid=project)
        body = {"data": [{"gid": "1", "name": "t"}], "next_page": {"offset": "o0"}}
        for _ in range(80):
            server.faults.append(Fault(200, body))
        with pytest.raises(ApiError):
            client.list_project_tasks(project)


def test_an_unknown_object_is_a_plain_api_error():
    with FakeAsana() as server:
        client, _ = make(server)
        with pytest.raises(ApiError) as err:
            client.get_task("999")
        assert err.value.status == 404


def test_the_retry_after_header_is_parsed_defensively():
    assert orch_http.parse_retry_after("7", 1.0) == 7.0
    assert orch_http.parse_retry_after(" 2.5 ", 1.0) == 2.5
    assert orch_http.parse_retry_after(None, 1.0) == 1.0
    assert orch_http.parse_retry_after("soon", 1.0) == 1.0
    assert orch_http.parse_retry_after("-3", 1.0) == 1.0


# ---------------------------------------------------------------- the request loop as an invariant over seeded worlds

@pytest.mark.parametrize("seed", range(60))
def test_the_request_loop_never_exceeds_its_budget_and_never_resends_a_post(seed):
    rng = random.Random(seed)
    outcomes = [rng.choice(["429", "429big", "503", "drop", "400"]) for _ in range(rng.randint(1, 8))] + ["ok"]
    method = rng.choice(["GET", "POST"])
    max_retries = rng.randint(0, 4)
    seen: list[str] = []
    slept: list[float] = []
    script = iter(outcomes)

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.method)
        step = next(script)
        if step == "429":
            return httpx.Response(429, headers={"Retry-After": "3"}, json={"errors": [{"message": "slow"}]})
        if step == "429big":
            return httpx.Response(429, headers={"Retry-After": "999"}, json={"errors": [{"message": "slow"}]})
        if step == "503":
            return httpx.Response(503, json={"errors": [{"message": "Server Error"}]})
        if step == "drop":
            raise httpx.ConnectError("dropped")
        if step == "400":
            return httpx.Response(400, json={"errors": [{"message": "bad"}]})
        return httpx.Response(200, json={"data": {}})

    client = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://x")
    try:
        orch_http.send(client, method, "/y", sleep=slept.append, max_retries=max_retries, max_wait=60.0)
    except (ApiError, OutcomeUnknown):
        pass
    assert len(seen) <= max_retries + 1
    assert all(w <= 60.0 for w in slept)
    if method == "POST":
        ambiguous = [i for i, o in enumerate(outcomes) if o in ("503", "drop")]
        if ambiguous:
            assert len(seen) <= ambiguous[0] + 1, "a POST was resent after an answer that left its outcome unknown"
    assert len(slept) <= len(seen)
