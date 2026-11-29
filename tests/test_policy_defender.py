"""The Microsoft Defender for Endpoint checks of the policy baseline (app/policy_baseline/defender.py): the baseline's `defender` section, a worked example for every item and defect, the Graph reader's
three new calls against the stand-in server, the report and the command line, and 400 seeded random tenants checked against a brute force oracle.

Nothing here ran against a Microsoft tenant: the stand-in (tests/graph_policy_fake.py) is written from the pages saved in docs/vendor-contract/graph-policy/, and the definitions of an item are this
tool's (the module docstring says so). Every refusal runs a positive control first (the same input without the defect passes).
"""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import policy_baseline as cli  # noqa: E402
import policy_oracle as oracle  # noqa: E402
from app.connectors.fake_http import Fault  # noqa: E402
from app.policy_baseline import BaselineError, GraphBroken, GraphNotFound, GraphPolicyClient, GraphRefused, check_tenants, evaluate, parse_baseline  # noqa: E402
from app.policy_baseline.defender import COLLECTION, flatten_settings  # noqa: E402
from app.policy_baseline.report import render_json, render_table  # noqa: E402
from graph_policy_fake import CA_PERMISSION, ENDPOINT_PERMISSION, INTUNE_PERMISSION, FakeGraphPolicy  # noqa: E402
from policy_fixtures import (AV_FAMILY, BASELINE_DICT, DEFENDER_SECTION, EDR_FAMILY, OTHER_FAMILY, SET_BEH, SET_CLOUD, SET_PUA, SET_RT, SET_TIMEOUT, catalog_policy, choice_row,  # noqa: E402
                             collection_row, defender_good_world, good_av_rows, good_world, legacy_atp, random_defender_world, simple_row)
from vendor_helpers import Sleeps, client, retrier, run  # noqa: E402

TOKEN = "tok-defender-0001"


def baseline_with(section):
    d = copy.deepcopy(BASELINE_DICT)
    d["defender"] = copy.deepcopy(section)
    return d


def findings(data, section=None, ca=None, comp=None):
    b = parse_baseline(baseline_with(section if section is not None else DEFENDER_SECTION))
    ca = ca if ca is not None else good_world()[0]
    return {f.requirement: f for f in evaluate(b, ca, comp, copy.deepcopy(data))}


# ---------------------------------------------------------------------------------------- the baseline's defender section


def test_the_sample_baseline_in_docs_carries_a_defender_section_and_loads():
    d = json.loads((Path(__file__).resolve().parents[1] / "docs" / "policy-baseline" / "baseline.sample.json").read_text(encoding="utf-8"))
    assert parse_baseline(d).defender.get("edr") is True and "antivirus" in parse_baseline(d).defender and "legacy_atp" in parse_baseline(d).defender


@pytest.mark.parametrize("section,why", [
    ({}, "must be an object with"),
    ({"edr": "yes"}, "defender.edr must be true or false"),
    ({"edr": False}, "asks for nothing"),
    ({"antivirus": {}}, "at least one setting"),
    ({"antivirus": {"": "x"}}, "no definition id"),
    ({"antivirus": {"some_setting": ""}}, "non-empty string"),
    ({"antivirus": {"some_setting": 1.5}}, "boolean, a whole number or a non-empty string"),
    ({"antivirus": {"some_setting": None}}, "boolean, a whole number or a non-empty string"),
    ({"legacy_atp": {}}, "at least one property"),
    ({"legacy_atp": {"somethingElse": True}}, "is not a property this tool reads"),
    ({"legacy_atp": {"allowSampleSharing": "yes"}}, "must be true or false"),
    ({"edr": True, "typo": 1}, "unknown defender key"),
])
def test_a_defender_section_that_is_wrong_is_refused_at_load_and_the_good_one_loads(section, why):
    parse_baseline(baseline_with(DEFENDER_SECTION))                   # positive control
    with pytest.raises(BaselineError, match=why):
        parse_baseline(baseline_with(section))


def test_a_baseline_without_the_section_checks_no_defender_item_and_a_false_edr_is_not_an_item():
    b = parse_baseline(copy.deepcopy(BASELINE_DICT))
    assert b.defender == {}
    out = {f.requirement for f in evaluate(b, good_world()[0], None, defender_good_world())}
    assert not any(r.startswith("defender.") for r in out)
    assert parse_baseline(baseline_with({"edr": False, "legacy_atp": {"allowSampleSharing": True}})).defender == {"legacy_atp": {"allowSampleSharing": True}}


# ---------------------------------------------------------------------------------------- the items, one defect at a time


def test_a_tenant_that_meets_the_defender_baseline_is_ok_on_all_three_items_and_names_the_policies():
    f = findings(defender_good_world())
    assert {k: v.status for k, v in f.items() if k.startswith("defender.")} == {"defender.edr": "ok", "defender.antivirus": "ok", "defender.legacy_atp": "ok"}
    assert f["defender.antivirus"].policies == (("av-1", "AV baseline"),) and f["defender.legacy_atp"].policies == (("atp-1", "MDE onboarding"),)


def test_the_defender_items_are_not_reported_when_the_defender_data_was_not_read():
    b = parse_baseline(baseline_with(DEFENDER_SECTION))
    assert not any(f.requirement.startswith("defender.") for f in evaluate(b, good_world()[0], None, None))     # not read
    assert any(f.requirement.startswith("defender.") for f in evaluate(b, good_world()[0], None, defender_good_world()))   # positive control


def test_edr_needs_an_assigned_policy_of_the_edr_family():
    world = defender_good_world()
    assert findings(world)["defender.edr"].status == "ok"
    world["policies"][1]["isAssigned"] = False
    f = findings(world)["defender.edr"]
    assert (f.status, f.detail) == ("weak", "closest policy has: not-assigned")
    world["policies"][1]["isAssigned"] = None                         # a missing answer is not "assigned"
    assert findings(world)["defender.edr"].status == "weak"
    world["policies"][1]["templateReference"]["templateFamily"] = OTHER_FAMILY
    assert findings(world)["defender.edr"].status == "missing"        # a firewall policy is not an EDR policy


@pytest.mark.parametrize("edit,defect", [
    (lambda rows: rows.pop(1), "%s:not-set" % SET_CLOUD),
    (lambda rows: rows.__setitem__(1, choice_row("r2", SET_CLOUD, SET_CLOUD + "_0")), "%s:'%s_0'" % (SET_CLOUD, SET_CLOUD)),
    (lambda rows: rows.__setitem__(2, simple_row("r3", SET_TIMEOUT, 49)), "%s:49" % SET_TIMEOUT),
    (lambda rows: rows.__setitem__(2, simple_row("r3", SET_TIMEOUT, "50")), "%s:'50'" % SET_TIMEOUT),                   # a string is not the whole number 50
    (lambda rows: rows.__setitem__(2, simple_row("r3", SET_TIMEOUT, True)), "%s:True" % SET_TIMEOUT),                   # and neither is a boolean
    (lambda rows: rows.append(choice_row("r9", SET_PUA, SET_PUA + "_1")), "%s:duplicate" % SET_PUA),
    (lambda rows: rows.__setitem__(3, collection_row("r4", SET_PUA)), "%s:'%s'" % (SET_PUA, COLLECTION)),
])
def test_an_antivirus_setting_that_is_missing_wrong_of_another_kind_twice_or_a_collection_is_a_named_defect(edit, defect):
    world = defender_good_world()
    assert findings(world)["defender.antivirus"].status == "ok"       # positive control
    edit(world["policies"][0]["settings"])
    f = findings(world)["defender.antivirus"]
    assert f.status == "weak" and f.detail == "closest policy has: " + defect, f.detail


def test_a_boolean_is_not_the_whole_number_one_and_one_is_not_true():
    policy = catalog_policy("av-1", AV_FAMILY)
    policy["settings"] = [simple_row("r1", "some_count", True)]
    world = {"policies": [policy], "configurations": []}
    f = findings(world, section={"antivirus": {"some_count": 1}})["defender.antivirus"]
    assert f.status == "weak" and "some_count:True" in f.detail                                 # True == 1 in Python, and the item must not pass on it
    policy["settings"] = [simple_row("r1", "some_count", 1)]
    assert findings(world, section={"antivirus": {"some_count": 1}})["defender.antivirus"].status == "ok"      # positive control
    policy["settings"] = [simple_row("r1", "some_flag", 1)]
    assert findings(world, section={"antivirus": {"some_flag": True}})["defender.antivirus"].status == "weak"


def test_an_antivirus_policy_that_is_not_assigned_is_weak_and_the_closest_candidate_is_named():
    world = defender_good_world()
    worse = catalog_policy("av-0", AV_FAMILY, assigned=False, name="Old AV")
    worse["settings"] = good_av_rows()[:2]
    world["policies"].append(worse)
    assert findings(world)["defender.antivirus"].policies == (("av-1", "AV baseline"),)                  # the clean one satisfies the item
    world["policies"][0]["isAssigned"] = False
    f = findings(world)["defender.antivirus"]
    assert f.status == "weak" and f.policies == (("av-1", "AV baseline"),) and f.detail == "closest policy has: not-assigned"
    world["policies"] = world["policies"][1:]
    assert findings(world)["defender.antivirus"].policies == (("av-0", "Old AV"),)
    assert findings({"policies": [], "configurations": []})["defender.antivirus"].status == "missing"


def test_a_setting_nested_under_another_is_found_and_a_group_of_settings_is_walked():
    rows = [choice_row("a", "outer", "outer_1", children=[choice_row("b", "middle", "middle_1", children=[simple_row("c", "inner", 3)["settingInstance"]])["settingInstance"]]),
            {"id": "g", "settingInstance": {"@odata.type": "#microsoft.graph.deviceManagementConfigurationGroupSettingCollectionInstance", "settingDefinitionId": "grp",
                                            "groupSettingCollectionValue": [{"children": [simple_row("d", "in_group", 9)["settingInstance"]]}]}}]
    assert flatten_settings(rows) == {"outer": ["outer_1"], "middle": ["middle_1"], "inner": [3], "in_group": [9]}
    assert flatten_settings([collection_row("x", "coll")]) == {"coll": [COLLECTION]}
    assert flatten_settings([{"id": "bad", "settingInstance": "not an object"}, "not a row"]) == {}


@pytest.mark.parametrize("props,status,detail", [
    ({"allowSampleSharing": True, "enableExpeditedTelemetryReporting": True}, "ok", ""),
    ({"allowSampleSharing": False, "enableExpeditedTelemetryReporting": True}, "weak", "closest policy has: allowSampleSharing:False"),
    ({"allowSampleSharing": True}, "weak", "closest policy has: enableExpeditedTelemetryReporting:not-returned"),
    ({"allowSampleSharing": "true", "enableExpeditedTelemetryReporting": 1}, "weak", "closest policy has: allowSampleSharing:'true'; enableExpeditedTelemetryReporting:1"),
    ({}, "unreadable", ""),
])
def test_a_legacy_defender_profile_is_checked_property_by_property_and_reported_unreadable_when_the_list_returns_only_base_fields(props, status, detail):
    world = {"policies": [], "configurations": [legacy_atp("atp-1", **props), {"@odata.type": "#microsoft.graph.windows10GeneralConfiguration", "id": "other", "displayName": "other", "allowSampleSharing": True}]}
    f = findings(world, section={"legacy_atp": DEFENDER_SECTION["legacy_atp"]})["defender.legacy_atp"]
    assert f.status == status and (not detail or f.detail == detail)
    assert findings({"policies": [], "configurations": [{"@odata.type": "#microsoft.graph.windows10GeneralConfiguration", "id": "o"}]}, section={"legacy_atp": DEFENDER_SECTION["legacy_atp"]})["defender.legacy_atp"].status == "missing"


def test_400_seeded_tenants_agree_with_the_brute_force_oracle_and_cover_every_status_and_defect_kind():
    seen_status, seen_defects = set(), set()
    for seed in range(400):
        section, data = random_defender_world(seed)
        want = oracle.evaluate_defender(section, copy.deepcopy(data))
        b = parse_baseline(baseline_with(section))
        got = []
        for f in evaluate(b, [], None, copy.deepcopy(data)):
            if not f.requirement.startswith("defender."):
                continue
            defects = sorted(f.detail[len("closest policy has: "):].split("; ")) if f.status == "weak" else []
            got.append({"requirement": f.requirement, "status": f.status, "defects": defects, "ids": sorted(p[0] for p in f.policies)})
        assert got == want, "seed %d" % seed
        for w in want:
            seen_status.add(w["status"])
            for d in w["defects"]:
                seen_defects.add(d.split(":")[0] if d == "not-assigned" else d.split(":", 1)[1].split(" ")[0].strip("'")[:14])
    assert seen_status == {"ok", "weak", "missing", "unreadable"}, seen_status
    assert {"not-assigned", "not-set", "duplicate", "not-returned", "<collection>"} <= seen_defects, seen_defects


# ---------------------------------------------------------------------------------------- the Graph reader's new calls


@pytest.fixture()
def server():
    with FakeGraphPolicy(default_page=2) as fake:
        yield fake


def stand_in(server, world=None, **kw):
    world = world or defender_good_world()
    settings = {p["id"]: p.get("settings", []) for p in world["policies"]}
    catalog = [{k: v for k, v in p.items() if k != "settings"} for p in world["policies"]]
    return server.add_tenant(TOKEN, ca=[], compliance=[], device_configs=world["configurations"], catalog=catalog, catalog_settings=settings,
                             permissions=kw.pop("permissions", {CA_PERMISSION, INTUNE_PERMISSION}), **kw)


def make(server, sleeps=None, **kw):
    return GraphPolicyClient(server.url, lambda: TOKEN, client=client(), retrier=retrier(sleeps, max_attempts=4), **kw)


def fetch(server, method, *args, **kw):
    async def go():
        c = make(server, **kw)
        try:
            return await getattr(c, method)(*args)
        finally:
            await c.aclose()
    return run(go())


def test_the_three_calls_read_every_page_in_order_with_no_query_parameter(server):
    world = defender_good_world()
    world["policies"] += [catalog_policy("p-%d" % i, EDR_FAMILY) for i in range(3)]
    world["configurations"] += [legacy_atp("atp-%d" % i) for i in range(2, 5)]
    stand_in(server, world)
    assert [p["id"] for p in fetch(server, "configuration_policies")] == ["av-1", "edr-1", "p-0", "p-1", "p-2"]
    assert [c["id"] for c in fetch(server, "device_configurations")] == ["atp-1", "atp-2", "atp-3", "atp-4"]
    assert [r["id"] for r in fetch(server, "policy_settings", "av-1")] == ["r1", "r2", "r3", "r4"]
    paths = [r.path for r in server.requests]
    assert "/v1.0/deviceManagement/configurationPolicies" in paths and "/v1.0/deviceManagement/configurationPolicies/av-1/settings" in paths and "/v1.0/deviceManagement/deviceConfigurations" in paths
    assert all(not r.query_all.get("$top") and r.headers["authorization"] == "Bearer " + TOKEN for r in server.requests if "deviceManagement" in r.path)


def test_defender_data_reads_only_what_the_baseline_asks_for(server):
    stand_in(server)
    assert set(fetch(server, "defender_data", {"legacy_atp": {"allowSampleSharing": True}})) == {"configurations"}
    assert not any("configurationPolicies" in r.path for r in server.requests)
    server.requests.clear()
    assert set(fetch(server, "defender_data", {"edr": True})) == {"policies"}
    assert not any(r.path.endswith("/settings") for r in server.requests)                  # an EDR policy is judged by isAssigned, so no settings call
    server.requests.clear()
    data = fetch(server, "defender_data", DEFENDER_SECTION)
    assert set(data) == {"configurations", "policies"}
    assert {r.path for r in server.requests if r.path.endswith("/settings")} == {"/v1.0/deviceManagement/configurationPolicies/av-1/settings"}   # settings of the antivirus policy only
    assert data["policies"][0]["settings"] and "settings" not in data["policies"][1]


def test_a_policy_id_is_one_path_segment_and_a_404_or_403_is_its_own_error(server):
    world = {"policies": [catalog_policy("odd/id?x=1", AV_FAMILY)], "configurations": []}
    world["policies"][0]["settings"] = good_av_rows()
    tenant = stand_in(server, world)
    tenant.catalog_settings["odd/id?x=1"] = good_av_rows()
    with pytest.raises(GraphNotFound):                                                       # the stand-in routes on a decoded path, so an encoded slash is not found: the id never splits the path
        fetch(server, "policy_settings", "odd/id?x=1")
    assert any(r.path.endswith("odd%2Fid%3Fx%3D1/settings") for r in server.requests)
    tenant.catalog_available = False
    with pytest.raises(GraphNotFound):
        fetch(server, "configuration_policies")
    tenant.catalog_available = True
    assert fetch(server, "configuration_policies")                                           # positive control
    tenant.permissions = {CA_PERMISSION}
    with pytest.raises(GraphRefused):
        fetch(server, "configuration_policies")


def test_the_endpoint_security_permission_alone_lists_the_policies_but_not_their_settings(server):
    stand_in(server, permissions={ENDPOINT_PERMISSION})
    assert len(fetch(server, "configuration_policies")) == 2
    with pytest.raises(GraphRefused):
        fetch(server, "policy_settings", "av-1")
    with pytest.raises(GraphRefused):
        fetch(server, "device_configurations")


def test_a_next_link_that_leaves_the_host_or_loops_is_refused_for_the_new_calls_too(server):
    stand_in(server, {"policies": [catalog_policy("p-%d" % i, EDR_FAMILY) for i in range(5)], "configurations": []})
    assert len(fetch(server, "configuration_policies")) == 5                                  # positive control
    server.next_override = "http://127.0.0.1:9/v1.0/deviceManagement/configurationPolicies?$skiptoken=x"
    with pytest.raises(GraphBroken, match="outside its own API"):
        fetch(server, "configuration_policies")
    server.next_override = None
    server.loop_back = True
    with pytest.raises(GraphBroken):
        fetch(server, "configuration_policies")


def test_a_429_on_the_settings_call_waits_what_retry_after_says_and_then_reads(server):
    stand_in(server)
    sleeps = Sleeps()
    server.faults.append(Fault(429, {"error": "slow"}, {"Retry-After": "4"}))
    assert fetch(server, "policy_settings", "av-1", sleeps=sleeps)
    assert sleeps.calls == [4.0] or sleeps.calls == [4]


# ---------------------------------------------------------------------------------------- the report and the command line


def defender_baseline_file(tmp_path, section=DEFENDER_SECTION):
    path = tmp_path / "baseline.json"
    path.write_text(json.dumps(baseline_with(section)), encoding="utf-8")
    return str(path)


def tenants_file(tmp_path, server, names=("ACME",)):
    path = tmp_path / "tenants.json"
    path.write_text(json.dumps({"tenants": [{"name": n.lower(), "graph_url": server.url, "token_env": n + "_TOKEN"} for n in names]}), encoding="utf-8")
    return str(path)


def test_the_command_line_reports_defender_drift_and_exits_1_and_a_clean_tenant_exits_0(tmp_path, monkeypatch, capsys, server):
    ca, comp = good_world()
    tenant = stand_in(server)
    tenant.ca, tenant.compliance = ca, comp
    monkeypatch.setenv("ACME_TOKEN", TOKEN)
    args = ["check", "--tenants", tenants_file(tmp_path, server), "--baseline", defender_baseline_file(tmp_path)]
    assert cli.main(args) == 0
    out = capsys.readouterr().out
    assert "defender.edr" in out and "defender.antivirus" in out and "defender.legacy_atp" in out and out.count(" ok ") >= 8
    tenant.catalog_settings["av-1"][2] = simple_row("r3", SET_TIMEOUT, 10)
    assert cli.main(args) == 1
    out = capsys.readouterr().out
    assert "weak" in out and "%s:10" % SET_TIMEOUT in out and "av-1 AV baseline" in out


def test_a_tenant_that_does_not_answer_the_settings_catalog_or_refuses_it_is_skipped_not_drifted(tmp_path, monkeypatch, capsys, server):
    ca, comp = good_world()
    tenant = stand_in(server)
    tenant.ca, tenant.compliance = ca, comp
    monkeypatch.setenv("ACME_TOKEN", TOKEN)
    args = ["check", "--tenants", tenants_file(tmp_path, server), "--baseline", defender_baseline_file(tmp_path), "--format", "json"]
    assert cli.main(args) == 0                                                                # positive control
    capsys.readouterr()
    tenant.catalog_available = False
    assert cli.main(args) == 0                                                                # nothing to report on Defender is not drift
    rows = json.loads(capsys.readouterr().out)
    assert "not available" in rows[0]["defender_skipped"] and not any(f["requirement"].startswith("defender.") for f in rows[0]["findings"])
    assert any(f["requirement"] == "mfa_for_admins" for f in rows[0]["findings"])             # the Conditional Access items are still reported
    tenant.catalog_available = True
    tenant.permissions = {CA_PERMISSION, INTUNE_PERMISSION}
    tenant.licensed = False
    assert cli.main(args) == 0
    assert "refused" in json.loads(capsys.readouterr().out)[0]["defender_skipped"]


def test_the_table_has_a_skipped_row_for_defender(tmp_path, monkeypatch, capsys, server):
    ca, comp = good_world()
    tenant = stand_in(server)
    tenant.ca, tenant.compliance = ca, comp
    tenant.catalog_available = False
    monkeypatch.setenv("ACME_TOKEN", TOKEN)
    assert cli.main(["check", "--tenants", tenants_file(tmp_path, server), "--baseline", defender_baseline_file(tmp_path)]) == 0
    assert "defender" in capsys.readouterr().out.split("skipped")[0].splitlines()[-1]


def test_check_tenants_without_a_defender_section_makes_no_defender_call(server):
    ca, comp = good_world()
    tenant = stand_in(server)
    tenant.ca, tenant.compliance = ca, comp
    results = run(check_tenants([("acme", lambda: make(server))], parse_baseline(copy.deepcopy(BASELINE_DICT))))
    assert results[0].error is None and results[0].defender_skipped is None
    assert not any("configurationPolicies" in r.path or "deviceConfigurations" in r.path for r in server.requests)
    assert "defender_skipped" in render_json(results) and "defender" not in render_table(results).replace("defender_skipped", "")
