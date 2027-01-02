"""The HaloPSA, Hudu and Yeastar clients, the join over them and the MCP tools, against stand-in servers over real HTTP on 127.0.0.1.

They prove the requests built, how the documented response shapes are read, paging, token renewal, rate limits and what is refused. They do not prove
any vendor accepts a request: the servers are written from the vendors' public pages and no account was called.
"""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.connectors.base import AuthExpired, AuthRevoked, RateLimited, UpstreamBroken  # noqa: E402
from app.connectors.fake_http import Fault  # noqa: E402
from app.msp.desk import as_record, open_ticket_context  # noqa: E402
from app.msp.fakes import FakeHaloPSA, FakeHudu, FakeYeastar, demo_world, seed  # noqa: E402
from app.msp.halopsa import HaloPSAClient  # noqa: E402
from app.msp.hudu import HuduClient  # noqa: E402
from app.msp.mcp_server import Desk, handle  # noqa: E402
from app.msp.yeastar import YeastarClient  # noqa: E402
from vendor_helpers import Sleeps, client, retrier, run  # noqa: E402


@pytest.fixture()
def world():
    with demo_world() as servers:
        yield servers


def halo(server, sleeps=None, secret="halo-secret", **kw):
    return HaloPSAClient(base_url=server.url, client_id="halo-client", client_secret=secret, client=client(), retrier=retrier(sleeps), **kw)


def hudu(server, sleeps=None, key="hudu-key", **kw):
    return HuduClient(base_url=server.url, api_key=key, client=client(), retrier=retrier(sleeps), **kw)


def pbx(server, sleeps=None, secret="pbx-secret", **kw):
    return YeastarClient(base_url=server.url, client_id="pbx-client", client_secret=secret, client=client(), retrier=retrier(sleeps), **kw)


def paths(server, path):
    return [r for r in server.requests if r.path == path]


# ------------------------------------------------------------------ HaloPSA

def test_every_page_of_open_tickets_is_read_and_closed_ones_are_not_asked_for(world):
    server = world[0]
    got = run(halo(server).open_tickets())
    assert [t.id for t in got] == [4001, 4002, 4003]
    lists = paths(server, "/api/Tickets")
    assert [r.query["page_no"] for r in lists] == ["1", "2"]
    assert all(r.query["pageinate"] == "true" and r.query["open_only"] == "true" and r.query["page_size"] == "50" for r in lists)


def test_tickets_of_one_client_are_asked_for_by_id(world):
    server = world[0]
    assert [t.id for t in run(halo(server).open_tickets(client_id=12))] == [4002]
    assert paths(server, "/api/Tickets")[0].query["client_id"] == "12"


def test_the_token_is_asked_with_client_credentials_and_the_tenant_of_a_hosted_instance():
    with FakeHaloPSA(tenant="acme") as server:
        assert run(halo(server, tenant="acme").open_tickets()) == []
        token = paths(server, "/auth/token")[0]
        assert token.query == {"tenant": "acme"} and b"grant_type=client_credentials" in token.body and b"scope=all" in token.body
        with pytest.raises(AuthExpired):
            run(halo(server).open_tickets())


def test_a_wrong_halo_secret_is_an_auth_error_and_never_shows_the_secret(world):
    with pytest.raises(AuthExpired) as error:
        run(halo(world[0], secret="wrong-secret").open_tickets())
    assert "wrong-secret" not in str(error.value) and not paths(world[0], "/api/Tickets")
    assert "wrong-secret" not in repr(halo(world[0], secret="wrong-secret"))


def test_an_expired_halo_token_is_replaced_once(world):
    server = world[0]
    api = halo(server)

    async def twice():
        await api.open_tickets()
        await api.open_tickets()
        assert server.issued == ["halo-token-1"]
        server.valid.clear()
        return await api.open_tickets()

    assert len(run(twice())) == 3 and server.issued == ["halo-token-1", "halo-token-2"]


def test_a_halo_token_that_never_works_stops_after_one_renewal(world):
    server = world[0]
    api = halo(server)

    async def refused():
        await api.ticket(4001)
        server.faults.extend([Fault(401), Fault(200, {"access_token": "x"}), Fault(401)])
        await api.ticket(4001)

    with pytest.raises(AuthExpired):
        run(refused())
    assert not server.faults


def test_an_update_changes_only_what_was_asked_and_carries_the_id(world):
    server = world[0]
    got = run(halo(server).update_ticket(4001, priority_id=1))
    assert got.priority_id == 1 and got.summary.startswith("Front desk")
    assert server.changes == [{"id": 4001, "priority_id": 1}]


@pytest.mark.parametrize("ticket_id, change", [(0, {"priority_id": 1}), (None, {"priority_id": 1}), (True, {"status_id": 2}),
                                               (4001, {}), (4001, {"priority_id": 0})])
def test_an_update_that_could_create_a_ticket_or_change_nothing_is_not_sent(world, ticket_id, change):
    with pytest.raises(ValueError):
        run(halo(world[0]).update_ticket(ticket_id, **change))
    assert not world[0].requests


def test_a_server_that_ignores_the_page_number_is_reported(world):
    server = world[0]
    page = {"record_count": 9, "tickets": [{"id": 1}, {"id": 2}]}
    server.faults.extend([Fault(200, {"access_token": "t"}), Fault(200, page), Fault(200, page)])
    with pytest.raises(UpstreamBroken):
        run(halo(server).open_tickets())


# ------------------------------------------------------------------ Hudu

def test_hudu_pages_are_read_until_an_empty_one_with_the_key_in_its_header(world):
    server = world[1]
    got = run(hudu(server).companies())
    assert [c.id for c in got] == [101, 102, 103]
    lists = paths(server, "/api/v1/companies")
    assert [r.query["page"] for r in lists] == ["1", "2", "3"]
    assert all(r.headers["x-api-key"] == "hudu-key" for r in lists)


def test_assets_and_articles_are_those_of_the_company(world):
    server = world[1]
    api = hudu(server)

    async def both():
        return await api.assets(101), await api.articles(102)

    assets, articles = run(both())
    assert [a.name for a in assets] == ["DENTAL-FW01", "DENTAL-SW01", "Front desk handset"]
    assert [a.name for a in articles] == ["New starter checklist"]


def test_a_record_of_another_company_is_refused(world):
    server = world[1]
    server.faults.append(Fault(200, {"assets": [{"id": 4, "company_id": 102, "name": "MARINE-DC01"}]}))
    server.faults.append(Fault(200, {"assets": []}))
    with pytest.raises(UpstreamBroken):
        run(hudu(server).assets(101))


def test_a_rejected_hudu_key_is_reported_at_once(world):
    with pytest.raises(AuthRevoked):
        run(hudu(world[1], key="expired").companies())
    assert len(world[1].requests) == 1


def test_a_server_that_repeats_one_page_is_reported(world):
    server = world[1]
    page = {"companies": [{"id": 1, "name": "a"}]}
    server.faults.extend([Fault(200, page), Fault(200, page)])
    with pytest.raises(UpstreamBroken):
        run(hudu(server).companies())


# ------------------------------------------------------------------ Yeastar

def test_every_extension_page_is_read_with_the_token_and_a_user_agent(world):
    server = world[2]
    got = run(pbx(server).extensions())
    assert [e.number for e in got] == ["1001", "1002", "1003"]
    lists = paths(server, "/openapi/v1.0/extension/list")
    assert [r.query["page"] for r in lists] == ["1", "2"]
    assert all(r.query["access_token"] == "pbx-token-1" for r in lists)
    assert all(r.headers["user-agent"] == "OpenAPI" for r in server.requests)
    assert json.loads(paths(server, "/openapi/v1.0/get_token")[0].body) == {"username": "pbx-client", "password": "pbx-secret"}


def test_calls_come_newest_first_and_paging_stops_at_the_date_asked(world):
    server = world[2]
    api = pbx(server)
    assert [c.key for c in run(api.calls())] == ["c4", "c3", "c2", "c1"]
    server.requests.clear()
    recent = run(pbx(server).calls(since=datetime(2026, 12, 24, 8, 30, tzinfo=timezone.utc)))
    assert [c.key for c in recent] == ["c4"] and len(paths(server, "/openapi/v1.0/cdr/list")) == 1


def test_since_without_a_time_zone_is_refused(world):
    with pytest.raises(ValueError):
        run(pbx(world[2]).calls(since=datetime(2026, 12, 1)))


def test_an_empty_pbx_answers_without_a_data_list():
    with FakeYeastar() as server:
        assert run(pbx(server).extensions()) == [] and run(pbx(server).calls()) == []


def test_a_wrong_pbx_secret_is_an_auth_error(world):
    with pytest.raises(AuthExpired) as error:
        run(pbx(world[2], secret="wrong-secret").extensions())
    assert "wrong-secret" not in str(error.value) and len(world[2].requests) == 1


def test_errcode_10004_asks_for_a_new_token_once(world):
    server = world[2]
    api = pbx(server)

    async def twice():
        await api.extensions()
        server.valid.clear()
        return await api.extensions()

    assert len(run(twice())) == 3 and server.issued == ["pbx-token-1", "pbx-token-2"]


@pytest.mark.parametrize("errcode, error", [(10005, AuthRevoked), (70087, AuthRevoked), (40002, UpstreamBroken), (-2, UpstreamBroken)])
def test_a_failure_inside_a_200_answer_is_raised(world, errcode, error):
    server = world[2]
    api = pbx(server)

    async def failing():
        await api.extensions()
        server.faults.append(Fault(200, {"errcode": errcode, "errmsg": "FAILURE"}))
        await api.extensions()

    with pytest.raises(error):
        run(failing())


# ------------------------------------------------------------------ errors all three share

READS = [(0, halo, "open_tickets"), (1, hudu, "companies"), (2, pbx, "extensions")]


@pytest.mark.parametrize("index, make, method", READS)
def test_a_rate_limit_is_waited_out_as_the_server_asks(world, index, make, method):
    server, sleeps = world[index], Sleeps()
    server.faults.append(Fault(429, headers={"Retry-After": "7"}))
    assert run(getattr(make(server, sleeps), method)())
    assert sleeps.calls == [7.0]


@pytest.mark.parametrize("index, make, method", READS)
def test_a_server_that_keeps_failing_is_given_up_on(world, index, make, method):
    server = world[index]
    server.faults.extend([Fault(503)] * 3)
    with pytest.raises(RateLimited):
        run(getattr(make(server), method)())
    assert len(server.requests) == 3


@pytest.mark.parametrize("index, make, method", READS)
@pytest.mark.parametrize("fault, error", [(Fault(403), AuthRevoked), (Fault(400), UpstreamBroken), (Fault(200, b"<html>"), UpstreamBroken),
                                          (Fault(200, [1]), UpstreamBroken)])
def test_a_refusal_or_an_unreadable_answer_is_a_typed_error(world, index, make, method, fault, error):
    server = world[index]
    api = make(server)

    async def failing():
        await getattr(api, method)()
        server.faults.append(fault)
        await getattr(api, method)()

    with pytest.raises(error):
        run(failing())


# ------------------------------------------------------------------ the join

def context_of(servers, **kw):
    return run(open_ticket_context(halo(servers[0]), hudu(servers[1]), pbx(servers[2]), **kw))


def test_each_open_ticket_gets_its_company_record_extension_and_last_call(world):
    first, second, third = context_of(world)
    assert first.company.id == 101 and [a.name for a in first.assets][0] == "DENTAL-FW01" and first.articles[0].id == 1
    assert (first.extension.number, first.last_call.key, first.gaps) == ("1001", "c4", ())
    assert (second.company.id, second.extension.number, second.last_call.key) == (102, "1002", "c2")  # the email matches whatever its case
    assert third.extension is None and third.last_call is None and third.gaps == ("no extension has the caller's email",)
    json.dumps([as_record(c) for c in (first, second, third)])


def test_nothing_is_attached_when_the_match_is_not_certain(world):
    world[1].records["companies"].append({"id": 104, "name": "example dental studio"})
    world[2].extensions.append({"id": 9, "number": "1009", "email_addr": "DANA@dental.example"})
    first = context_of(world)[0]
    assert first.company is None and first.assets == () and first.extension is None
    assert first.gaps == ("2 Hudu companies have this name", "2 extensions share the caller's email")


def test_a_ticket_with_no_user_and_no_known_company_says_so(world):
    world[0].tickets = [{"id": 1, "client_name": "Nobody Ltd", "client_id": 99}]
    only = context_of(world)[0]
    assert only.gaps == ("no Hudu company has this name", "the ticket names no user")


def test_no_open_ticket_calls_nothing_else():
    with FakeHaloPSA() as a, FakeHudu() as b, FakeYeastar() as c:
        seed(a, b, c)
        a.tickets = []
        assert context_of((a, b, c)) == [] and not b.requests and not c.requests


# ------------------------------------------------------------------ the MCP tools

def ask(world, method, params=None, ident=1):
    desk = Desk(halo(world[0]), hudu(world[1]), pbx(world[2]))
    return run(handle(desk, {"jsonrpc": "2.0", "id": ident, "method": method, "params": params or {}}))


def test_the_server_lists_two_tools(world):
    assert [t["name"] for t in ask(world, "tools/list")["result"]["tools"]] == ["open_tickets", "set_ticket_priority"]


def test_the_priority_tool_writes_to_halo(world):
    answer = ask(world, "tools/call", {"name": "set_ticket_priority", "arguments": {"ticket_id": 4001, "priority_id": 2}})["result"]
    assert not answer["isError"] and json.loads(answer["content"][0]["text"]) == {"ticket_id": 4001, "priority_id": 2}
    assert world[0].changes == [{"id": 4001, "priority_id": 2}]


@pytest.mark.parametrize("arguments", [{"ticket_id": 4001, "priority_id": 9}, {"ticket_id": 4001}, {"priority_id": 2}])
def test_a_bad_tool_call_is_an_error_answer_and_writes_nothing(world, arguments):
    answer = ask(world, "tools/call", {"name": "set_ticket_priority", "arguments": arguments})["result"]
    assert answer["isError"] and world[0].changes == []


def test_the_server_answers_over_stdio_with_the_stand_ins(tmp_path):
    log = tmp_path / "requests.log"
    messages = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "open_tickets", "arguments": {}}}]
    done = subprocess.run([sys.executable, "-m", "app.msp.mcp_server", "--standins", "--log", str(log)], cwd=ROOT, text=True, encoding="utf-8",
                          input="".join(json.dumps(m) + "\n" for m in messages), capture_output=True, timeout=60)
    assert done.returncode == 0, done.stderr
    answers = [json.loads(line) for line in done.stdout.splitlines()]
    assert [a["id"] for a in answers] == [1, 2]
    assert [t["ticket"]["id"] for t in json.loads(answers[1]["result"]["content"][0]["text"])] == [4001, 4002, 4003]
    written = log.read_text(encoding="utf-8")
    assert "halopsa POST /auth/token -> 200" in written and "yeastar GET /openapi/v1.0/cdr/list -> 200" in written
    assert "token-" not in written and "secret" not in written


def test_a_deleted_help_desk_user_leaves_the_other_tickets_listed(world):
    server, second, third = world
    named = [t for t in run(halo(server).open_tickets()) if t.user_id and t.user_id > 0]
    del server.users[named[0].user_id]
    contexts = run(open_ticket_context(halo(server), hudu(second), pbx(third)))
    assert len(contexts) == 3
    lost = next(c for c in contexts if c.ticket.id == named[0].id)
    assert lost.caller is None and "the ticket's user is no longer in HaloPSA" in lost.gaps
