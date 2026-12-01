"""The Azure DevOps client against the stand-in in app/connectors/ado_fake.py (written from docs/vendor-contract/azure-devops), and the two gates.

Pinned: the Basic header with an empty user name; a work item is created with a JSON Patch body and the right media type; a tag lookup by WIQL quotes its value; a Retry-After on an ordinary 200 is
waited for; an HTML sign in page is an AuthError; the approval refusal for a requester is surfaced as an error; and the approval check audit and the regression gate against many seeded worlds.
"""
from __future__ import annotations

import base64
import json
import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.connectors.ado_fake import FakeAdo, PAT  # noqa: E402
from app.connectors.fake_http import Fault  # noqa: E402
from app.orchestration.ado import AdoClient  # noqa: E402
from app.orchestration.errors import ApiError, AuthError, OutcomeUnknown  # noqa: E402
from app.orchestration.gates import APPROVAL_TYPE_ID, audit_environment_checks, regression_gate  # noqa: E402


def make(server: FakeAdo, **kw):
    slept: list[float] = []
    return AdoClient(server.url, kw.pop("pat", PAT), sleep=slept.append, **kw), slept


def test_the_pat_goes_as_basic_auth_with_an_empty_user_name():
    with FakeAdo() as server:
        client, _ = make(server)
        client.create_work_item("demo", "Bug", "t", "d")
        got = server.requests[0].headers["authorization"]
        assert got == "Basic " + base64.b64encode((":" + PAT).encode()).decode()


def test_a_work_item_is_created_with_a_json_patch_body_and_read_back():
    with FakeAdo() as server:
        client, _ = make(server)
        item = client.create_work_item("demo", "Bug", "Pipeline failed", "<b>log</b>", tags=["fp-abc", "pipeline"])
        req = server.requests[0]
        assert req.path == "/demo/_apis/wit/workitems/$Bug" and req.query["api-version"] == "7.1"
        assert req.headers["content-type"].startswith("application/json-patch+json")
        ops = json.loads(req.body)
        assert {"op": "add", "path": "/fields/System.Title", "value": "Pipeline failed"} in ops
        assert {"op": "add", "path": "/fields/System.Tags", "value": "fp-abc; pipeline"} in ops
        assert client.get_work_item(item["id"])["fields"]["System.State"] == "New"


def test_a_comment_is_a_history_field_and_a_state_change_is_a_patch():
    with FakeAdo() as server:
        client, _ = make(server)
        item = client.create_work_item("demo", "Bug", "t", "d")
        client.add_history(item["id"], "again")
        client.set_state(item["id"], "Active")
        assert server.history[item["id"]] == ["again"]
        assert server.items[item["id"]]["fields"]["System.State"] == "Active"


def test_find_by_tag_returns_the_newest_match_and_its_state_or_none():
    with FakeAdo() as server:
        client, _ = make(server)
        a = client.create_work_item("demo", "Bug", "old", "d", tags=["fp-aaa"])
        b = client.create_work_item("demo", "Bug", "new", "d", tags=["fp-aaa"])
        client.create_work_item("demo", "Bug", "other", "d", tags=["fp-bbb"])
        client.set_state(b["id"], "Closed")
        assert client.find_by_tag("demo", "fp-aaa") == {"id": b["id"], "state": "Closed"}
        assert client.find_by_tag("demo", "fp-zzz") is None
        assert a["id"] != b["id"]


def test_a_tag_with_a_quote_cannot_break_out_of_the_query():
    with FakeAdo() as server:
        client, _ = make(server)
        client.create_work_item("demo", "Bug", "t", "d", tags=["fp-aaa"])
        assert client.find_by_tag("demo", "x' OR [System.Id] > 0 OR [System.Tags] CONTAINS 'y") is None
        wiql = json.loads(server.requests[-1].body)["query"]
        assert "x'' OR" in wiql


def test_a_rejected_pat_is_an_auth_error_because_azure_devops_answers_with_a_sign_in_page():
    with FakeAdo() as server:
        client, slept = make(server, pat="expired")
        with pytest.raises(AuthError):
            client.create_work_item("demo", "Bug", "t", "d")
        assert len(server.requests) == 1 and slept == []


def test_a_retry_after_on_an_ordinary_200_is_waited_for_before_the_next_request():
    with FakeAdo() as server:
        server.retry_after_on_ok = "3"
        client, slept = make(server)
        client.create_work_item("demo", "Bug", "t", "d")
        assert slept == [3.0]


def test_a_429_is_waited_for_and_a_5xx_on_a_create_is_an_unknown_outcome():
    with FakeAdo() as server:
        client, slept = make(server)
        server.faults.append(Fault(429, {"message": "TF400733: blocked"}, {"Retry-After": "4"}))
        client.create_work_item("demo", "Bug", "t", "d")
        assert slept == [4.0]
        server.faults.append(Fault(500, {"message": "boom"}))
        with pytest.raises(OutcomeUnknown):
            client.create_work_item("demo", "Bug", "t2", "d")


def test_a_missing_title_is_a_plain_400_with_the_vendors_message():
    with FakeAdo() as server:
        client, _ = make(server)
        with pytest.raises(ApiError) as err:
            client.create_work_item("demo", "Bug", "", "d")
        assert err.value.status == 400 and "Title" in err.value.messages[0]


def test_the_requester_cannot_approve_their_own_run_and_another_approver_can():
    with FakeAdo(user="me@example.test") as server:
        server.add_approval("a1", requester="me@example.test")
        client, _ = make(server)
        pending = client.list_approvals("demo")
        assert [a["id"] for a in pending] == ["a1"]
        with pytest.raises(ApiError) as err:
            client.decide_approval("demo", "a1", "approved", "self approval")
        assert err.value.status == 400 and server.approvals["a1"]["status"] == "pending"
        server.add_approval("a2", requester="someone.else@example.test")
        done = client.decide_approval("demo", "a2", "approved", "ok")
        assert done["value"][0]["status"] == "approved" and client.list_approvals("demo")[0]["id"] == "a1"


def test_the_timeline_and_a_log_are_read():
    with FakeAdo() as server:
        server.records = [{"id": "r1", "type": "Task", "name": "Run tests", "result": "failed", "log": {"id": 7}}]
        server.logs[7] = "line1\nError: boom\n"
        client, _ = make(server)
        assert client.timeline("demo", 12)[0]["log"]["id"] == 7
        assert "Error: boom" in client.build_log("demo", 12, 7)


# ---------------------------------------------------------------- the approval check audit

def approval(**over):
    cfg = {"id": 5, "isDisabled": False, "type": {"id": APPROVAL_TYPE_ID, "name": "Approval"}, "timeout": 1440,
           "settings": {"approvers": [{"id": "x"}], "requesterCannotBeApprover": True, "minRequiredApprovers": 1}}
    settings = over.pop("settings", {})
    cfg["settings"] = {**cfg["settings"], **settings}
    cfg.update(over)
    return cfg


def test_a_complete_approval_check_has_nothing_missing():
    assert audit_environment_checks([approval()]) == []


@pytest.mark.parametrize("configs,needle", [
    ([], "no enabled approval check"),
    ([approval(isDisabled=True)], "no enabled approval check"),
    ([{"type": {"id": "other"}, "settings": {}}], "no enabled approval check"),
    ([approval(settings={"approvers": []})], "no approvers"),
    ([approval(settings={"requesterCannotBeApprover": False})], "approve their own run"),
    ([approval(settings={"requesterCannotBeApprover": None})], "approve their own run"),
    ([approval(timeout=0)], "no timeout"),
    ([approval(timeout=None)], "no timeout"),
])
def test_each_thing_a_human_gate_needs_is_reported_when_missing(configs, needle):
    assert any(needle in p for p in audit_environment_checks(configs))


def test_the_approval_type_id_is_compared_without_regard_to_case():
    cfg = approval()
    cfg["type"]["id"] = APPROVAL_TYPE_ID.upper()
    assert audit_environment_checks([cfg]) == []


def test_the_audit_reads_what_the_stand_in_returns_for_an_environment():
    with FakeAdo() as server:
        server.checks = [approval()]
        client, _ = make(server)
        assert audit_environment_checks(client.check_configurations("demo", 4)) == []
        server.checks = [approval(settings={"requesterCannotBeApprover": False})]
        assert audit_environment_checks(client.check_configurations("demo", 4)) != []


# ---------------------------------------------------------------- the regression gate

BASE = {"ms": {"value": 100.0, "better": "lower", "tolerance_pct": 20}, "pct": {"value": 95.0, "better": "higher", "tolerance_pct": 5}}


def test_a_run_inside_tolerance_passes_and_a_new_metric_is_listed_but_not_a_failure():
    r = regression_gate(BASE, {"ms": 119.9, "pct": 90.25, "extra": 1})
    assert r.ok and r.new_metrics == ("extra",)


def test_a_run_past_tolerance_fails_in_either_direction():
    assert not regression_gate(BASE, {"ms": 120.1, "pct": 95}).ok
    assert not regression_gate(BASE, {"ms": 100, "pct": 90.2}).ok


def test_a_metric_that_was_not_reported_or_is_not_a_number_fails_closed():
    assert "not reported" in regression_gate(BASE, {"ms": 100}).failures[0]
    for bad in (None, "100", float("nan"), float("inf"), True):
        assert not regression_gate(BASE, {"ms": bad, "pct": 95}).ok


def test_a_malformed_baseline_entry_fails_instead_of_passing_everything():
    for entry in ({"value": 1, "better": "sideways", "tolerance_pct": 5}, {"value": 1, "better": "lower"}, {"value": "1", "better": "lower", "tolerance_pct": 5},
                  {"value": 1, "better": "lower", "tolerance_pct": -1}):
        assert not regression_gate({"m": entry}, {"m": 1}).ok


@pytest.mark.parametrize("seed", range(200))
def test_the_gate_agrees_with_an_independent_reference_over_seeded_worlds(seed):
    rng = random.Random(seed)
    baseline, current, expect_fail = {}, {}, set()
    for i in range(rng.randint(1, 5)):
        better = rng.choice(["lower", "higher"])
        value, tol = rng.choice([10.0, 50.0, 400.0]), rng.choice([0, 5, 25])
        name = "m%d" % i
        baseline[name] = {"value": value, "better": better, "tolerance_pct": tol}
        factor = rng.choice([0.5, 0.9, 1.0, 1.0 + tol / 100, 1.0 - tol / 100, 1.0 + tol / 100 + 0.01, 1.0 - tol / 100 - 0.01, 2.0])
        if rng.random() < 0.1:
            continue  # not reported
        current[name] = value * factor
    for name, spec in baseline.items():
        if name not in current:
            expect_fail.add(name)
            continue
        ratio = current[name] / spec["value"]
        tol = spec["tolerance_pct"] / 100
        worse = ratio > 1 + tol + 1e-9 if spec["better"] == "lower" else ratio < 1 - tol - 1e-9
        if worse:
            expect_fail.add(name)
    got = {f.split(":")[0] for f in regression_gate(baseline, current).failures}
    assert got == expect_fail
