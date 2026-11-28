"""scripts/policy_baseline.py end to end: tenants file, baseline file, token variables, the stand-in Graph server, the table and JSON output and the exit codes.

Every refusal runs a positive control first. The server is the stand-in written from the saved pages (tests/graph_policy_fake.py): none of this ran against a Microsoft tenant.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import policy_baseline as cli  # noqa: E402
from graph_policy_fake import CA_PERMISSION, FakeGraphPolicy  # noqa: E402
from policy_fixtures import BASELINE_DICT, BG_GROUP, ca_policy, good_world  # noqa: E402

TOKENS = {"ACME": "tok-acme-0001", "BIRCH": "tok-birch-0002", "BAD": "tok-never-issued-0003"}


@pytest.fixture()
def world(tmp_path, monkeypatch):
    with FakeGraphPolicy(default_page=2) as server:
        ca, comp = good_world()
        server.add_tenant(TOKENS["ACME"], ca=ca, compliance=comp)
        bca, bcomp = good_world()
        bca[2]["conditions"]["users"]["excludeUsers"] = []            # a break glass gap on the compliant device policy
        bca[1]["state"] = "enabledForReportingButNotEnforced"          # legacy auth block only reports
        bcomp[0]["bitLockerEnabled"] = False
        server.add_tenant(TOKENS["BIRCH"], ca=bca, compliance=bcomp)
        baseline = tmp_path / "baseline.json"
        baseline.write_text(json.dumps(BASELINE_DICT), encoding="utf-8")
        for name, token in TOKENS.items():
            monkeypatch.setenv(name + "_TOKEN", token)

        def tenants(*names):
            path = tmp_path / ("tenants-%s.json" % "-".join(names))
            path.write_text(json.dumps({"tenants": [{"name": n.lower(), "graph_url": server.url, "token_env": n + "_TOKEN"} for n in names]}), encoding="utf-8")
            return str(path)

        yield server, str(baseline), tenants


def check(capsys, tenants, baseline, *extra):
    code = cli.main(["check", "--tenants", tenants, "--baseline", baseline, *extra])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_a_tenant_that_meets_the_baseline_exits_0(world, capsys):
    _, baseline, tenants = world
    code, out, _ = check(capsys, tenants("ACME"), baseline)
    assert code == 0
    assert "0 item(s) drifted from the baseline, 0 tenant(s) could not be read" in out
    assert out.count(" ok ") >= 5


def test_a_tenant_that_drifts_exits_1_and_the_table_names_each_item_and_policy(world, capsys):
    _, baseline, tenants = world
    code, out, _ = check(capsys, tenants("ACME", "BIRCH"), baseline)
    assert code == 1
    lines = {(l.split()[0], l.split()[1]): l for l in out.splitlines() if l.startswith(("acme", "birch"))}
    assert " ok " in lines[("acme", "block_legacy_auth")] and " ok " in lines[("acme", "break_glass_excluded")]
    assert " weak " in lines[("birch", "block_legacy_auth")] and "state:enabledForReportingButNotEnforced" in lines[("birch", "block_legacy_auth")]
    assert " gap " in lines[("birch", "break_glass_excluded")] and "c-device" in lines[("birch", "break_glass_excluded")]
    assert " weak " in lines[("birch", "intune.windows10")] and "bitLockerEnabled:False" in lines[("birch", "intune.windows10")]
    assert "3 item(s) drifted from the baseline, 0 tenant(s) could not be read" in out


def test_json_output_has_one_entry_per_tenant_with_its_findings(world, capsys):
    _, baseline, tenants = world
    code, out, _ = check(capsys, tenants("ACME", "BIRCH"), baseline, "--format", "json")
    data = json.loads(out)
    assert code == 1 and [t["tenant"] for t in data] == ["acme", "birch"] and [t["drift"] for t in data] == [0, 3]
    gap = next(f for f in data[1]["findings"] if f["requirement"] == "break_glass_excluded")
    assert gap["status"] == "gap" and gap["policies"][0]["id"] == "c-device"


def test_a_tenant_that_cannot_be_read_exits_3_and_the_others_are_still_reported(world, capsys):
    _, baseline, tenants = world
    code, out, err = check(capsys, tenants("ACME"), baseline)
    assert code == 0                                                   # positive control
    code, out, err = check(capsys, tenants("ACME", "BAD", "BIRCH"), baseline)
    assert code == 3
    assert any(l.startswith("bad") and "(tenant)" in l and "error" in l for l in out.splitlines())
    assert "GraphRefused" in out and "HTTP 401" in out
    assert any(l.startswith("acme") and " ok " in l for l in out.splitlines()) and any(l.startswith("birch") and " gap " in l for l in out.splitlines())
    assert TOKENS["BAD"] not in out + err and TOKENS["ACME"] not in out + err and "1 tenant(s) could not be read" in out


def test_a_missing_token_variable_stops_the_run_before_any_call(world, capsys, monkeypatch):
    server, baseline, tenants = world
    path = tenants("ACME")
    assert check(capsys, path, baseline)[0] == 0                       # positive control
    server.requests.clear()
    monkeypatch.delenv("ACME_TOKEN")
    code, out, err = check(capsys, path, baseline)
    assert code == 2 and "ACME_TOKEN" in err and server.requests == []


def test_a_damaged_baseline_stops_the_run_with_exit_2(world, capsys, tmp_path):
    server, baseline, tenants = world
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({**BASELINE_DICT, "conditional_access": ["nope"]}), encoding="utf-8")
    code, out, err = check(capsys, tenants("ACME"), str(bad))
    assert code == 2 and "baseline:" in err and "nope" in err
    assert check(capsys, tenants("ACME"), baseline)[0] == 0
    bad.write_text("{not json", encoding="utf-8")
    assert check(capsys, tenants("ACME"), str(bad))[0] == 2


def test_a_host_that_is_not_graph_stops_the_run_unless_it_is_allowed_by_name(world, capsys, tmp_path):
    _, baseline, _ = world
    path = tmp_path / "other.json"
    path.write_text(json.dumps({"tenants": [{"name": "x", "graph_url": "https://graph.example.test", "token_env": "ACME_TOKEN"}]}), encoding="utf-8")
    code, _, err = check(capsys, str(path), baseline)
    assert code == 2 and "tenants:" in err and "graph.example.test" in err


@pytest.mark.parametrize("content", ['{"tenants": []}', '{"tenants": [{"name": "a"}]}', '{"tenants": [{"name": "a", "graph_url": "u", "token_env": "T", "x": 1}]}', "[1]", "{broken"])
def test_a_tenants_file_that_is_wrong_is_refused(world, tmp_path, content):
    _, baseline, tenants = world
    bad = tmp_path / "t.json"
    bad.write_text(content, encoding="utf-8")
    cli.main(["check", "--tenants", tenants("ACME"), "--baseline", baseline])  # positive control (prints, returns 0)
    with pytest.raises(SystemExit):
        cli.main(["check", "--tenants", str(bad), "--baseline", baseline])


def test_a_tenant_listed_twice_is_refused(world, tmp_path):
    server, baseline, _ = world
    path = tmp_path / "dup.json"
    row = {"name": "a", "graph_url": server.url, "token_env": "ACME_TOKEN"}
    path.write_text(json.dumps({"tenants": [row, row]}), encoding="utf-8")
    with pytest.raises(SystemExit, match="twice"):
        cli.main(["check", "--tenants", str(path), "--baseline", baseline])


def test_a_tenant_without_the_intune_permission_still_gets_its_conditional_access_report_and_a_skipped_line(world, capsys):
    server, baseline, tenants = world
    server.tenants[TOKENS["ACME"]].permissions = {CA_PERMISSION}
    code, out, _ = check(capsys, tenants("ACME"), baseline)
    assert code == 0
    assert any(l.startswith("acme") and "intune" in l and "skipped" in l for l in out.splitlines())
    assert not any("intune.windows10" in l for l in out.splitlines())


def test_a_baseline_with_no_intune_section_never_asks_for_the_intune_list(world, capsys, tmp_path):
    server, _, tenants = world
    slim = tmp_path / "slim.json"
    slim.write_text(json.dumps({k: v for k, v in BASELINE_DICT.items() if k != "intune"}), encoding="utf-8")
    server.requests.clear()
    assert check(capsys, tenants("ACME"), str(slim))[0] == 0
    assert all("deviceManagement" not in r.path for r in server.requests)


def test_the_ca_policy_that_would_lock_out_break_glass_is_reported_by_name_in_the_table(world, capsys):
    server, baseline, tenants = world
    server.tenants[TOKENS["ACME"]].ca.append(ca_policy("zz-new", "CA099 require MFA for all", controls=["mfa"], exclude_groups=(BG_GROUP,)))
    code, out, _ = check(capsys, tenants("ACME"), baseline)
    assert code == 1 and "zz-new CA099 require MFA for all" in out


def test_page_size_reaches_the_conditional_access_request(world, capsys):
    server, baseline, tenants = world
    server.requests.clear()
    check(capsys, tenants("ACME"), baseline, "--page-size", "7")
    assert server.requests[0].query["$top"] == "7"


def test_a_throttle_that_asks_for_a_long_wait_is_reported_for_that_tenant_and_the_next_tenant_still_runs(world, capsys):
    from app.connectors.fake_http import Fault
    server, baseline, tenants = world
    assert check(capsys, tenants("ACME", "BIRCH"), baseline)[0] == 1            # positive control: no throttle, birch drifts
    server.faults.append(Fault(429, {}, {"Retry-After": "600"}))
    code, out, _ = check(capsys, tenants("ACME", "BIRCH"), baseline)
    assert code == 3
    assert any(l.startswith("acme") and "(tenant)" in l and "RateLimited" in l for l in out.splitlines())
    assert any(l.startswith("birch") and " gap " in l for l in out.splitlines())


def test_allow_host_reaches_the_client_and_without_it_only_graph_is_trusted(world, capsys, monkeypatch):
    server, baseline, tenants = world
    seen = []

    class Stub:
        def __init__(self, url, token, *, allowed_hosts, page_size):
            seen.append(allowed_hosts)

        async def conditional_access_policies(self):
            return []

        async def device_compliance_policies(self):
            return []

        async def aclose(self):
            return None

    monkeypatch.setattr(cli, "GraphPolicyClient", Stub)
    check(capsys, tenants("ACME"), baseline)
    check(capsys, tenants("ACME"), baseline, "--allow-host", "graph.microsoft.us")
    assert seen == [frozenset({"graph.microsoft.com"}), frozenset({"graph.microsoft.com", "graph.microsoft.us"})]
