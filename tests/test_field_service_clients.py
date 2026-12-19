"""The ServiceM8 and ServiceTitan clients against the stand-in servers in app/connectors/servicem8_fake.py and servicetitan_fake.py.

What is pinned, each by a test that a guard in tests/mutation_check_field_service.py breaks the code under:
  * ServiceM8: the API key goes in `X-API-Key`; an OAuth token in `Authorization: Bearer`; an expired OAuth token is refreshed once and the call repeated; a wrong API key is an AuthError and
    is never retried; the cursor starts at -1 and follows `x-next-cursor` to the last page; a cursor that does not advance is refused; a filter takes only eq, ne, gt, lt; a create returns the
    uuid and is not resent after a lost answer.
  * ServiceTitan: the token is a client credentials form post, every call carries the bearer and `ST-App-Key`, a stale token is fetched again once, paging ends at `hasMore` false, a wrong
    app key is an AuthError after one fresh token and no more.
  * seeded random worlds: whatever the page size, filter and faults, the clients return exactly the rows the server holds, each once.
"""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.connectors.fake_http import Fault  # noqa: E402
from app.connectors.servicem8_fake import API_KEY, FakeServiceM8  # noqa: E402
from app.connectors.servicetitan_fake import APP_KEY, CLIENT_ID, CLIENT_SECRET, TENANT, FakeServiceTitan  # noqa: E402
from app.orchestration.errors import ApiError, AuthError, OutcomeUnknown, RateLimitedError  # noqa: E402
from app.orchestration.servicem8 import ServiceM8Client, build_filter  # noqa: E402
from app.orchestration.servicetitan import ServiceTitanClient  # noqa: E402


def sm8(server: FakeServiceM8, **kw):
    slept: list[float] = []
    kw.setdefault("api_key", API_KEY)
    return ServiceM8Client(base_url=server.url, token_url=server.url + "/oauth/access_token", sleep=slept.append, **kw), slept


def st(server: FakeServiceTitan, **kw):
    slept: list[float] = []
    args = dict(tenant_id=TENANT, client_id=CLIENT_ID, client_secret=CLIENT_SECRET, app_key=APP_KEY)
    args.update(kw)
    return ServiceTitanClient(api_base=server.url, auth_base=server.url, sleep=slept.append, **args), slept


# ----------------------------------------------------------------------------- ServiceM8

def test_sm8_api_key_goes_in_the_x_api_key_header_and_oauth_in_bearer():
    with FakeServiceM8() as server:
        server.add("job", status="Quote")
        client, _ = sm8(server)
        assert len(list(client.list_all("job"))) == 1
        assert server.requests[0].headers["x-api-key"] == API_KEY and "authorization" not in server.requests[0].headers
        oauth, _ = sm8(server, api_key=None, access_token="access-1")
        list(oauth.list_all("job"))
        assert server.requests[-1].headers["authorization"] == "Bearer access-1" and "x-api-key" not in server.requests[-1].headers


def test_sm8_listing_starts_at_cursor_minus_one_and_follows_the_next_cursor_header():
    with FakeServiceM8() as server:
        for i in range(25):
            server.add("job", status="Quote", n=i)
        client, _ = sm8(server)
        rows = list(client.list_all("job", page_size=10))
        assert [r["n"] for r in rows] == list(range(25))
        cursors = [r.query["cursor"] for r in server.requests]
        assert cursors == ["-1", "10", "20"] and all(r.query["$top"] == "10" for r in server.requests)


def test_sm8_filter_is_sent_and_only_the_documented_operators_are_built():
    with FakeServiceM8() as server:
        server.add("job", status="Quote")
        server.add("job", status="Work Order")
        client, _ = sm8(server)
        rows = list(client.list_all("job", filter=build_filter("status", "eq", "Work Order")))
        assert [r["status"] for r in rows] == ["Work Order"]
        assert server.requests[0].query["$filter"] == "status eq 'Work Order'"
    assert build_filter("status", "ne", "Quote") == "status ne 'Quote'"
    for bad in (("status", "like", "x"), ("status", "eq", "O'Neil"), ("st atus", "eq", "x")):
        with pytest.raises(ValueError):
            build_filter(*bad)


def test_sm8_a_wrong_api_key_is_an_auth_error_and_is_not_retried():
    with FakeServiceM8() as server:
        client, slept = sm8(server, api_key="wrong")
        with pytest.raises(AuthError):
            list(client.list_all("job"))
        assert len(server.requests) == 1 and slept == []


def test_sm8_an_expired_oauth_token_is_refreshed_once_and_the_call_repeated():
    with FakeServiceM8() as server:
        server.add("job", status="Quote")
        client, _ = sm8(server, api_key=None, access_token="access-1", refresh_token="refresh-1", client_id="app", client_secret="s")
        server.expire_access()
        assert len(list(client.list_all("job"))) == 1
        assert client.refreshes == 1 and server.refreshes == 1
        refresh = [r for r in server.requests if r.path == "/oauth/access_token"][0]
        assert b"grant_type=refresh_token" in refresh.body and b"refresh_token=refresh-1" in refresh.body
        assert server.requests[-1].headers["authorization"] == "Bearer " + server.access_token
        list(client.list_all("job"))                       # the new token works with no second refresh
        assert server.refreshes == 1


def test_sm8_a_refused_refresh_token_stops_the_call():
    with FakeServiceM8() as server:
        client, _ = sm8(server, api_key=None, access_token="access-1", refresh_token="stale", client_id="app", client_secret="s")
        server.expire_access()
        with pytest.raises(AuthError):
            list(client.list_all("job"))
        assert server.refreshes == 0


def test_sm8_oauth_without_a_refresh_token_cannot_refresh():
    with FakeServiceM8() as server:
        client, _ = sm8(server, api_key=None, access_token="access-1")
        server.expire_access()
        with pytest.raises(AuthError):
            list(client.list_all("job"))


def test_sm8_a_cursor_that_does_not_advance_is_refused_not_followed_for_ever():
    with FakeServiceM8() as server:
        server.add("job")
        server.faults += [Fault(200, [{"uuid": "a"}], {"x-next-cursor": "7"}), Fault(200, [{"uuid": "b"}], {"x-next-cursor": "7"})]
        client, _ = sm8(server)
        with pytest.raises(ApiError, match="did not advance"):
            list(client.list_all("job"))


def test_sm8_a_429_waits_exactly_the_retry_after_the_vendor_sent():
    with FakeServiceM8() as server:
        server.add("job")
        server.faults.append(Fault(429, {"message": "slow down"}, {"Retry-After": "3"}))
        client, slept = sm8(server)
        assert len(list(client.list_all("job"))) == 1
        assert slept == [3.0]
        server.faults.append(Fault(429, {}, {"Retry-After": "600"}))
        with pytest.raises(RateLimitedError):
            list(client.list_all("job"))


def test_sm8_create_returns_the_uuid_and_a_lost_answer_is_outcome_unknown_not_a_resend():
    with FakeServiceM8() as server:
        client, _ = sm8(server)
        uuid = client.create("job", {"status": "Quote", "job_address": "1 Test St"})
        assert uuid == server.records["job"][0]["uuid"] and json.loads(server.requests[0].body)["status"] == "Quote"
        server.faults.append(Fault(0, drop=True))
        with pytest.raises(OutcomeUnknown):
            client.create("job", {"status": "Quote"})
        assert len(server.records["job"]) == 1


# ----------------------------------------------------------------------------- ServiceTitan

def test_st_token_is_a_client_credentials_form_post_and_every_call_carries_bearer_and_app_key():
    with FakeServiceTitan() as server:
        server.set_rows("jpm", "jobs", [{"id": 1}])
        client, _ = st(server)
        assert list(client.list_all("jpm", "jobs")) == [{"id": 1}]
        token_call, data_call = server.requests
        assert token_call.path == "/connect/token" and b"grant_type=client_credentials" in token_call.body and b"client_id=cid.test" in token_call.body
        assert data_call.headers["authorization"] == "Bearer tok-1" and data_call.headers["st-app-key"] == APP_KEY
        assert data_call.path == "/jpm/v2/tenant/%s/jobs" % TENANT


def test_st_paging_follows_has_more_to_the_last_page_and_fetches_one_token_for_all_pages():
    with FakeServiceTitan() as server:
        server.set_rows("jpm", "jobs", [{"id": i} for i in range(23)])
        client, _ = st(server)
        assert [r["id"] for r in client.list_all("jpm", "jobs", page_size=10)] == list(range(23))
        assert client.token_requests == 1 and [r.query.get("page") for r in server.requests if r.path != "/connect/token"] == ["1", "2", "3"]


def test_st_a_stale_token_is_fetched_again_once_and_the_page_is_read_again():
    with FakeServiceTitan() as server:
        server.set_rows("jpm", "jobs", [{"id": 1}])
        client, _ = st(server)
        list(client.list_all("jpm", "jobs"))
        server.expire_tokens()
        assert list(client.list_all("jpm", "jobs")) == [{"id": 1}]
        assert client.token_requests == 2


def test_st_a_wrong_app_key_is_an_auth_error_after_one_fresh_token_and_no_more():
    with FakeServiceTitan() as server:
        server.set_rows("jpm", "jobs", [{"id": 1}])
        client, _ = st(server, app_key="nope")
        with pytest.raises(AuthError):
            list(client.list_all("jpm", "jobs"))
        assert client.token_requests == 2 and len(server.requests) == 4


def test_st_wrong_client_secret_is_an_auth_error_from_the_token_endpoint():
    with FakeServiceTitan() as server:
        client, _ = st(server, client_secret="bad")
        with pytest.raises(AuthError):
            list(client.list_all("jpm", "jobs"))


def test_st_another_tenant_is_a_403_auth_error():
    with FakeServiceTitan() as server:
        client, _ = st(server, tenant_id="999")
        with pytest.raises(AuthError):
            list(client.list_all("jpm", "jobs"))


def test_st_an_empty_page_that_says_more_is_refused():
    with FakeServiceTitan() as server:
        client, _ = st(server)
        client._fetch_token()
        server.faults.append(Fault(200, {"page": 1, "pageSize": 5, "hasMore": True, "data": []}))
        with pytest.raises(ApiError, match="does not advance"):
            list(client.list_all("jpm", "jobs", page_size=5))


# ----------------------------------------------------------------------------- seeded random worlds

@pytest.mark.parametrize("seed", range(40))
def test_random_worlds_return_exactly_the_rows_the_server_holds_each_once(seed):
    rnd = random.Random(seed)
    n = rnd.randint(0, 120)
    page = rnd.randint(1, 50)
    with FakeServiceM8() as m8, FakeServiceTitan() as ti:
        statuses = ["Quote", "Work Order", "Completed"]
        for i in range(n):
            m8.add("job", status=rnd.choice(statuses), n=i)
        ti.set_rows("jpm", "jobs", [{"id": i} for i in range(n)])
        want = rnd.choice(statuses + [None])
        flt = build_filter("status", "eq", want) if want else None
        # a 429 or a 500 lands on a random request; both clients must still return every row exactly once
        for server in (m8, ti):
            for _ in range(rnd.randint(0, 3)):
                server.faults.append(Fault(rnd.choice([429, 500, 503]), {"message": "x"}, {"Retry-After": "1"}))
        c8, _ = sm8(m8)
        got8 = [r["n"] for r in c8.list_all("job", filter=flt, page_size=page)]
        expect8 = [r["n"] for r in m8.records["job"] if want is None or r["status"] == want]
        assert got8 == expect8
        ct, _ = st(ti)
        # the token call eats one scripted fault at most; a 5xx on the token endpoint is an ApiError, so seed the fault after it
        ti.faults.clear()
        ct._fetch_token()
        for _ in range(rnd.randint(0, 3)):
            ti.faults.append(Fault(rnd.choice([429, 500, 503]), {}, {"Retry-After": "1"}))
        assert [r["id"] for r in ct.list_all("jpm", "jobs", page_size=page)] == list(range(n))
