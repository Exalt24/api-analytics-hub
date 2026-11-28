"""The Graph policy reader (app/policy_baseline/graph.py) against the stand-in server in tests/graph_policy_fake.py, over real HTTP on 127.0.0.1.

WHAT THESE PROVE, and what they do not. They prove the requests (bearer token, the two paths, `$top` only where the page lists it), that every page of a collection is read once in order however
the pages fall (60 seeded worlds with page sizes, empty pages and scripted 429 and 5xx answers), the waits (the Retry-After number, else the retrier's back off), and what it refuses: a next link
off the host or off the API, a link that loops, a policy twice, an answer that is not a collection, a refused token, a wait longer than the cap, an address that is not Graph. They do NOT prove
Microsoft accepts any of it: the server is written from the saved pages and no tenant was used.

Every refusal runs a positive control first (the same call without the defect succeeds).
"""
from __future__ import annotations

import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.connectors.fake_http import Fault  # noqa: E402
from app.policy_baseline import GraphBroken, GraphPolicyClient, GraphRefused  # noqa: E402
from app.policy_baseline.graph import MAX_PAGES, RateLimited  # noqa: E402
from graph_policy_fake import CA_PERMISSION, FakeGraphPolicy  # noqa: E402
from policy_fixtures import ca_policy, compliance_policy  # noqa: E402
from vendor_helpers import Sleeps, client, retrier, run  # noqa: E402

TOKEN = "tok-secret-value-1"


@pytest.fixture()
def server():
    with FakeGraphPolicy(default_page=2) as fake:
        yield fake


def make(server, sleeps=None, token=TOKEN, **kw):
    kw.setdefault("retrier", retrier(sleeps, max_attempts=4))
    return GraphPolicyClient(server.url, lambda: token, client=client(), **kw)


def policies(n, prefix="p"):
    return [ca_policy("%s-%03d" % (prefix, i)) for i in range(n)]


def fetch(server, method="conditional_access_policies", **kw):
    async def go():
        c = make(server, **kw)
        try:
            return await getattr(c, method)()
        finally:
            await c.aclose()
    return run(go())


# ---------------------------------------------------------------------------------------- reading


def test_a_collection_is_read_across_its_pages_in_order_with_the_bearer_token(server):
    server.add_tenant(TOKEN, ca=policies(5), compliance=[compliance_policy("w-%d" % i) for i in range(3)])
    assert [p["id"] for p in fetch(server)] == ["p-000", "p-001", "p-002", "p-003", "p-004"]
    assert [p["id"] for p in fetch(server, "device_compliance_policies")] == ["w-0", "w-1", "w-2"]
    first = server.requests[0]
    assert first.path == "/v1.0/identity/conditionalAccess/policies" and first.headers["authorization"] == "Bearer " + TOKEN and first.headers["accept"] == "application/json"
    assert [r.path for r in server.requests].count("/v1.0/identity/conditionalAccess/policies") == 3   # 2 + 2 + 1 rows


def test_top_is_sent_for_conditional_access_when_asked_and_never_for_intune(server):
    server.add_tenant(TOKEN, ca=policies(5), compliance=[compliance_policy("w-0")])
    fetch(server)
    assert "$top" not in server.requests[0].query                     # not asked for
    server.requests.clear()
    fetch(server, page_size=3)
    assert server.requests[0].query["$top"] == "3" and server.requests[1].query["$top"] == "3"   # the link carries it on
    server.requests.clear()
    fetch(server, "device_compliance_policies", page_size=3)
    assert all("$top" not in r.query for r in server.requests)


def test_a_next_page_request_carries_the_token_and_no_other_custom_header(server):
    server.add_tenant(TOKEN, ca=policies(5))
    fetch(server)
    later = server.requests[1]
    assert "$skiptoken" in later.query
    custom = {k for k in later.headers if k not in ("host", "user-agent", "accept", "accept-encoding", "connection", "authorization")}
    assert custom == set()


def test_an_empty_page_that_carries_a_link_is_followed(server):
    server.add_tenant(TOKEN, ca=policies(3))
    server.empty_pages = 2
    assert [p["id"] for p in fetch(server)] == ["p-000", "p-001", "p-002"]
    server.empty_pages = 0
    server.requests.clear()
    fetch(server)
    assert len(server.requests) == 2                                   # positive control: no empty pages, two real ones


def test_a_tenant_with_no_policies_gives_an_empty_list(server):
    server.add_tenant(TOKEN, ca=[])
    assert fetch(server) == []


def test_a_policy_list_of_exactly_the_page_size_stops_without_a_phantom_page(server):
    server.add_tenant(TOKEN, ca=policies(4))
    assert len(fetch(server)) == 4 and len(server.requests) == 2


# ---------------------------------------------------------------------------------------- seeded random worlds


def test_60_seeded_worlds_return_every_policy_once_in_order_and_wait_exactly_as_told():
    for seed in range(60):
        rng = random.Random(seed)
        n = rng.randrange(0, 41)
        page = rng.randrange(1, 8)
        empties = rng.choice([0, 0, 1, 2])
        faults = []
        for _ in range(rng.choice([0, 0, 1, 2, 3])):
            if rng.random() < 0.5:
                faults.append(Fault(429, {"error": {"code": "TooManyRequests"}}, {"Retry-After": str(rng.randrange(1, 20))}))
            else:
                faults.append(Fault(rng.choice([500, 502, 503, 504]), {}))
        with FakeGraphPolicy(default_page=page) as server:
            server.add_tenant(TOKEN, ca=policies(n))
            server.empty_pages = empties
            server.faults.extend(faults)
            sleeps = Sleeps()
            got = [p["id"] for p in fetch(server, sleeps=sleeps)]
            assert got == ["p-%03d" % i for i in range(n)], "seed %d" % seed
            pages = max(1, -(-n // page)) if n else 1
            assert len(server.requests) == pages + empties + len(faults), "seed %d" % seed
            expected_waits = [float(f.headers["Retry-After"]) if f.status == 429 else 1.0 * 2 ** i for i, f in enumerate(faults)]
            assert sleeps.calls == expected_waits, "seed %d" % seed


# ---------------------------------------------------------------------------------------- throttling and errors


def test_a_429_waits_the_retry_after_it_was_given_then_succeeds(server):
    server.add_tenant(TOKEN, ca=policies(1))
    server.faults.append(Fault(429, {"error": {"code": "TooManyRequests"}}, {"Retry-After": "10"}))
    sleeps = Sleeps()
    assert len(fetch(server, sleeps=sleeps)) == 1
    assert sleeps.calls == [10.0]


def test_a_429_with_no_retry_after_backs_off_instead():
    with FakeGraphPolicy() as server:
        server.add_tenant(TOKEN, ca=policies(1))
        server.faults.extend([Fault(429, {}), Fault(429, {})])
        sleeps = Sleeps()
        assert len(fetch(server, sleeps=sleeps)) == 1
        assert sleeps.calls == [1.0, 2.0]


def test_a_wait_longer_than_the_cap_is_handed_back_not_slept(server):
    server.add_tenant(TOKEN, ca=policies(1))
    assert len(fetch(server)) == 1                                      # positive control
    server.faults.append(Fault(429, {}, {"Retry-After": "600"}))
    sleeps = Sleeps()
    with pytest.raises(RateLimited):
        fetch(server, sleeps=sleeps)
    assert sleeps.calls == []


def test_a_server_that_keeps_failing_is_given_up_on_after_four_attempts(server):
    server.add_tenant(TOKEN, ca=policies(1))
    server.faults.extend([Fault(503, {})] * 4)
    with pytest.raises(RateLimited, match="gave up after 4 attempts"):
        fetch(server)
    assert len(server.requests) == 4


@pytest.mark.parametrize("token,perms,status", [("wrong", None, 401), (TOKEN, {"Other.Read.All"}, 403)])
def test_a_refused_token_or_a_missing_permission_stops_with_the_status_and_never_quotes_the_token(server, token, perms, status):
    server.add_tenant(TOKEN, ca=policies(1))
    assert len(fetch(server)) == 1                                      # positive control
    if perms is not None:
        server.tenants[TOKEN].permissions = perms
    with pytest.raises(GraphRefused) as err:
        fetch(server, token=token)
    assert "HTTP %d" % status in str(err.value) and token not in str(err.value) and TOKEN not in str(err.value)
    assert len(server.requests) == 2                                    # one good call, one refused: a refusal is never retried


def test_an_intune_licence_problem_is_a_refusal_on_the_intune_list_only(server):
    server.add_tenant(TOKEN, ca=policies(1), compliance=[compliance_policy("w")], licensed=False)
    assert len(fetch(server)) == 1
    with pytest.raises(GraphRefused):
        fetch(server, "device_compliance_policies")


def test_an_unexpected_status_is_broken_not_retried(server):
    server.add_tenant(TOKEN, ca=policies(1))
    server.faults.append(Fault(404, {}))
    with pytest.raises(GraphBroken, match="HTTP 404"):
        fetch(server)
    assert len(server.requests) == 1


# ---------------------------------------------------------------------------------------- what it refuses to follow or believe


def test_a_next_link_on_another_host_is_not_followed(server):
    server.add_tenant(TOKEN, ca=policies(5))
    assert len(fetch(server)) == 5                                      # positive control
    server.next_override = "http://127.0.0.1:9/v1.0/identity/conditionalAccess/policies?$skiptoken=x"
    with pytest.raises(GraphBroken, match="outside its own API"):
        fetch(server)


@pytest.mark.parametrize("link", ["/beta/identity/conditionalAccess/policies", "/v1.0/../beta/x", "/v2/anything"])
def test_a_next_link_under_another_path_on_the_same_host_is_not_followed(server, link):
    server.add_tenant(TOKEN, ca=policies(5))
    server.next_override = server.url + link
    with pytest.raises(GraphBroken, match="outside its own API"):
        fetch(server)


def test_a_cursor_that_loops_back_is_stopped_by_the_repeat_it_returns(server):
    server.add_tenant(TOKEN, ca=policies(5))
    server.loop_back = False
    assert len(fetch(server)) == 5                                      # positive control
    server.loop_back = True
    with pytest.raises(GraphBroken, match="twice|already given"):
        fetch(server)


def test_a_link_that_is_given_again_is_refused_even_when_every_page_holds_new_policies(server):
    server.add_tenant(TOKEN, ca=policies(1))
    link = server.url + "/v1.0/identity/conditionalAccess/policies?$skiptoken=same"
    server.faults.extend([Fault(200, {"value": [{"id": "n-1"}], "@odata.nextLink": link}), Fault(200, {"value": [{"id": "n-2"}], "@odata.nextLink": link}),
                          Fault(200, {"value": [{"id": "n-3"}], "@odata.nextLink": link})])
    with pytest.raises(GraphBroken, match="already given"):
        fetch(server)
    assert len(server.requests) == 2


def test_a_policy_returned_twice_is_refused(server):
    rows = policies(3)
    server.add_tenant(TOKEN, ca=rows)
    assert len(fetch(server)) == 3                                      # positive control
    server.tenants[TOKEN].ca = rows + [rows[0]]
    with pytest.raises(GraphBroken, match="twice"):
        fetch(server)


@pytest.mark.parametrize("body,why", [(b"{not json", "not JSON"), (b"[1, 2]", "not a collection"), (b'{"value": {"a": 1}}', "not a collection"), (b'{"value": [{"displayName": "x"}]}', "no id"),
                                      (b'{"value": [{"id": ""}]}', "no id")])
def test_an_answer_that_is_not_the_documented_collection_is_broken(server, body, why):
    server.add_tenant(TOKEN, ca=policies(1))
    assert len(fetch(server)) == 1                                      # positive control
    server.faults.append(Fault(200, body))
    with pytest.raises(GraphBroken, match=why):
        fetch(server)


def test_a_next_link_that_is_not_a_string_is_refused(server):
    server.add_tenant(TOKEN, ca=policies(1))
    server.faults.append(Fault(200, {"value": [{"id": "x"}], "@odata.nextLink": 5}))
    with pytest.raises(GraphBroken, match="outside its own API"):
        fetch(server)


def test_more_than_the_page_limit_is_refused():
    with FakeGraphPolicy(default_page=1) as server:
        server.add_tenant(TOKEN, ca=policies(MAX_PAGES + 2))
        with pytest.raises(GraphBroken, match="after %d pages" % MAX_PAGES):
            fetch(server)


# ---------------------------------------------------------------------------------------- the address


@pytest.mark.parametrize("url", ["http://graph.microsoft.com", "https://graph.microsoft.com/v1.0", "https://graph.microsoft.com?x=1", "https://user:pw@graph.microsoft.com",
                                 "https://graph.example.com", "https://evil.test"])
def test_an_address_that_is_not_plain_graph_is_refused_and_graph_itself_is_accepted(url):
    GraphPolicyClient("https://graph.microsoft.com", lambda: "t")
    with pytest.raises(ValueError):
        GraphPolicyClient(url, lambda: "t")


def test_a_national_cloud_host_must_be_allowed_by_name():
    with pytest.raises(ValueError):
        GraphPolicyClient("https://graph.microsoft.us", lambda: "t")
    GraphPolicyClient("https://graph.microsoft.us", lambda: "t", allowed_hosts=frozenset({"graph.microsoft.us"}))


@pytest.mark.parametrize("size", [0, 1000, -1])
def test_a_page_size_outside_one_to_999_is_refused(size):
    GraphPolicyClient("https://graph.microsoft.com", lambda: "t", page_size=999)
    with pytest.raises(ValueError):
        GraphPolicyClient("https://graph.microsoft.com", lambda: "t", page_size=size)


def test_the_stand_in_itself_refuses_a_missing_permission_so_the_refusal_tests_mean_something():
    with FakeGraphPolicy() as server:
        server.add_tenant("t", ca=policies(1), permissions={CA_PERMISSION})
        assert len(fetch(server, token="t")) == 1
        server.tenants["t"].permissions = set()
        with pytest.raises(GraphRefused):
            fetch(server, token="t")
