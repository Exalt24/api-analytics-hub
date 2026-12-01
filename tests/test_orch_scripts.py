"""The command line scripts and the two modules that connect the pieces (the timeline reader and the ticket resolution handler), run against the stand-in servers."""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import ado_report_failure  # noqa: E402
import audit_approval_gate  # noqa: E402
import failure_to_ticket  # noqa: E402
import measure_orchestration  # noqa: E402
import regression_gate  # noqa: E402
from app.connectors.ado_fake import FakeAdo, PAT  # noqa: E402
from app.connectors.asana_fake import FakeAsana, TOKEN  # noqa: E402
from app.orchestration.asana import AsanaClient  # noqa: E402
from app.orchestration.errors import ApiError  # noqa: E402
from app.orchestration.failure_ticket import AsanaSink, FailureReport, FailureTicketFlow  # noqa: E402
from app.orchestration.ledger import Ledger  # noqa: E402
from app.orchestration.pipeline_report import reports_from_timeline, stage_of  # noqa: E402
from app.orchestration.resolution import TicketResolutionHandler  # noqa: E402

TIMELINE = [
    {"id": "s1", "parentId": None, "type": "Stage", "name": "RegressionGate", "result": "failed"},
    {"id": "j1", "parentId": "s1", "type": "Job", "name": "Gate", "result": "failed"},
    {"id": "t1", "parentId": "j1", "type": "Task", "name": "Run the gate", "result": "failed", "log": {"id": 7}, "issues": [{"type": "error", "message": "REGRESSION: ms is past the limit"}]},
    {"id": "t2", "parentId": "j1", "type": "Task", "name": "Checkout", "result": "succeeded", "log": {"id": 6}},
    {"id": "s2", "parentId": None, "type": "Stage", "name": "Deploy", "result": "skipped"},
    {"id": "s3", "parentId": None, "type": "Stage", "name": "ReportFailure", "result": None},
    {"id": "t3", "parentId": "s3", "type": "Task", "name": "File the ticket", "result": None, "log": {"id": 9}},
]


# ---------------------------------------------------------------- the timeline reader

def test_only_failed_tasks_are_reported_each_with_its_stage_and_log_tail():
    logs = {7: "x" * 7000 + "\nError: gate failed", 6: "fine", 9: "me"}
    reports = reports_from_timeline(TIMELINE, lambda i: logs[i], pipeline="web-ci", run_id="41", run_url="u", branch="main")
    assert len(reports) == 1 and reports[0].stage == "RegressionGate" and reports[0].branch == "main"
    assert reports[0].log_text.endswith("Error: gate failed") and "REGRESSION: ms is past the limit" in reports[0].log_text and len(reports[0].log_text) < 6300


def test_the_reporting_stage_never_files_a_ticket_about_itself():
    names = [r.stage for r in reports_from_timeline(TIMELINE, lambda i: "", pipeline="p", run_id="1", run_url="u")]
    assert "ReportFailure" not in names


def test_a_failed_task_with_no_log_and_no_issue_still_gets_a_report():
    recs = [{"id": "s", "type": "Stage", "name": "S", "result": "failed"}, {"id": "t", "parentId": "s", "type": "Task", "name": "Boom", "result": "failed"}]
    out = reports_from_timeline(recs, lambda i: "", pipeline="p", run_id="1", run_url="u")
    assert out[0].log_text == "task Boom failed with no log"


def test_a_task_with_no_stage_above_it_says_so_and_a_cycle_cannot_hang():
    by_id = {"a": {"id": "a", "parentId": "b", "type": "Job"}, "b": {"id": "b", "parentId": "a", "type": "Job"}}
    assert stage_of({"id": "t", "parentId": "a", "type": "Task"}, by_id) == "(no stage)"


# ---------------------------------------------------------------- the resolution handler

def asana_flow(server, project, clock=None):
    client = AsanaClient(TOKEN, server.url, sleep=lambda s: None)
    ledger = Ledger()
    return client, ledger, FailureTicketFlow(ledger, AsanaSink(client, project), comment_gap=0)


def event(gid, action="changed", rtype="task"):
    return {"action": action, "resource": {"gid": gid, "resource_type": rtype}}


def test_completing_a_ticket_in_asana_marks_it_closed_and_the_next_failure_reopens_it():
    with FakeAsana() as server:
        project = server.add_project("P1")
        client, ledger, flow = asana_flow(server, project)
        handler = TicketResolutionHandler(ledger, client)
        out = flow.handle(FailureReport("p", "s", "1", "u", "Error: boom"))
        server.tasks[out.ref]["completed"] = True
        handler(event(out.ref))
        assert ledger.ticket(out.fingerprint)["state"] == "closed"
        assert flow.handle(FailureReport("p", "s", "2", "u", "Error: boom")).action == "reopened"
        handler(event(out.ref))
        assert ledger.ticket(out.fingerprint)["state"] == "open"
        assert "ticket_closed_in_asana" in [r["action"] for r in ledger.audit_rows()]


def test_a_ticket_deleted_in_asana_is_forgotten_so_the_next_failure_makes_a_new_one():
    with FakeAsana() as server:
        project = server.add_project("P1")
        client, ledger, flow = asana_flow(server, project)
        handler = TicketResolutionHandler(ledger, client)
        out = flow.handle(FailureReport("p", "s", "1", "u", "Error: boom"))
        del server.tasks[out.ref]
        server.projects[project].remove(out.ref)
        handler(event(out.ref, "deleted"))
        assert ledger.ticket(out.fingerprint) is None
        assert flow.handle(FailureReport("p", "s", "2", "u", "Error: boom")).action == "created"


def test_a_task_that_vanished_before_the_handler_read_it_is_forgotten_too():
    with FakeAsana() as server:
        project = server.add_project("P1")
        client, ledger, flow = asana_flow(server, project)
        out = flow.handle(FailureReport("p", "s", "1", "u", "Error: boom"))
        del server.tasks[out.ref]
        TicketResolutionHandler(ledger, client)(event(out.ref))
        assert ledger.ticket(out.fingerprint) is None


def test_events_for_other_tasks_other_resources_and_other_actions_are_ignored():
    with FakeAsana() as server:
        project = server.add_project("P1")
        client, ledger, flow = asana_flow(server, project)
        handler = TicketResolutionHandler(ledger, client)
        out = flow.handle(FailureReport("p", "s", "1", "u", "Error: boom"))
        before = len(server.requests)
        handler(event("999999"))
        handler(event(out.ref, rtype="story"))
        handler(event(out.ref, action="added"))
        assert len(server.requests) == before and ledger.ticket(out.fingerprint)["state"] == "open"


def test_an_asana_failure_while_reading_the_task_is_raised_so_the_receiver_counts_a_failed_try():
    with FakeAsana() as server:
        project = server.add_project("P1")
        client, ledger, flow = asana_flow(server, project)
        out = flow.handle(FailureReport("p", "s", "1", "u", "Error: boom"))
        server.token = "rotated"
        with pytest.raises(ApiError):
            TicketResolutionHandler(ledger, client)(event(out.ref))


# ---------------------------------------------------------------- failure_to_ticket

def test_the_script_files_one_asana_task_and_a_repeat_adds_no_second(tmp_path, monkeypatch, capsys):
    with FakeAsana() as server:
        project = server.add_project("P1")
        monkeypatch.setenv("ASANA_TOKEN", TOKEN)
        log = tmp_path / "build.log"
        log.write_text("Error: boom\n", encoding="utf-8")
        argv = ["--sink", "asana", "--asana-base", server.url, "--asana-project", project, "--log", str(log), "--pipeline", "p", "--stage", "s", "--run-id", "1", "--run-url", "u",
                "--ledger-dir", str(tmp_path / "ledger"), "--comment-gap", "0"]
        assert failure_to_ticket.main(argv) == 0
        first = json.loads(capsys.readouterr().out)
        assert first["action"] == "created"
        assert failure_to_ticket.main(argv) == 0
        assert json.loads(capsys.readouterr().out)["action"] == "commented"
        assert len(server.tasks) == 1


def test_the_script_never_prints_the_token_and_refuses_to_run_without_one(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("ASANA_TOKEN", raising=False)
    log = tmp_path / "b.log"
    log.write_text("Error\n", encoding="utf-8")
    argv = ["--sink", "asana", "--asana-project", "1", "--log", str(log), "--pipeline", "p", "--stage", "s", "--run-id", "1", "--run-url", "u", "--ledger-dir", str(tmp_path)]
    assert failure_to_ticket.main(argv) == 1
    monkeypatch.setenv("ASANA_TOKEN", "super-secret-token-value")
    assert failure_to_ticket.main(argv[:2] + ["--asana-base", "http://127.0.0.1:9"] + argv[2:]) == 1
    captured = capsys.readouterr()
    assert "super-secret-token-value" not in captured.out + captured.err


def test_a_lost_answer_gives_exit_4_and_a_run_after_the_lease_finds_the_ticket(tmp_path, monkeypatch, capsys):
    with FakeAsana() as server:
        project = server.add_project("P1")
        monkeypatch.setenv("ASANA_TOKEN", TOKEN)
        log = tmp_path / "build.log"
        log.write_text("Error: boom\n", encoding="utf-8")
        argv = ["--sink", "asana", "--asana-base", server.url, "--asana-project", project, "--log", str(log), "--pipeline", "p", "--stage", "s", "--run-id", "1", "--run-url", "u",
                "--ledger-dir", str(tmp_path / "ledger")]
        server.lose_answers = 1
        assert failure_to_ticket.main(argv) == 4
        assert len(server.tasks) == 1
        assert failure_to_ticket.main(argv) == 3  # the lease from the unknown create is still held
        assert len(server.tasks) == 1


# ---------------------------------------------------------------- ado_report_failure

def ado_env(server, tmp=None):
    return {"ADO_PAT": PAT, "BUILD_BUILDID": "12", "SYSTEM_TEAMPROJECT": "demo", "SYSTEM_COLLECTIONURI": server.url + "/", "BUILD_DEFINITIONNAME": "web-ci", "BUILD_BUILDNUMBER": "20261201.3",
            "BUILD_SOURCEBRANCHNAME": "main"}


def test_the_pipeline_script_files_one_work_item_per_failed_task_from_the_timeline(tmp_path, capsys):
    with FakeAdo() as server:
        server.records = TIMELINE
        server.logs = {7: "step\nError: the gate failed\n"}
        assert ado_report_failure.main(["--ledger-dir", str(tmp_path)], env=ado_env(server)) == 0
        assert len(server.items) == 1
        item = next(iter(server.items.values()))
        assert item["fields"]["System.Title"].startswith("[fp-") and "RegressionGate" in item["fields"]["System.Title"]
        assert "Error: the gate failed" in item["fields"]["System.Description"]
        assert ado_report_failure.main(["--ledger-dir", str(tmp_path)], env=ado_env(server)) == 0
        assert len(server.items) == 1, "the same failure in the next run must not make a second work item"
        out = capsys.readouterr().out
        assert '"action": "created"' in out and '"action": "counted"' in out


def test_the_pipeline_script_also_files_an_asana_task_when_asked(tmp_path):
    with FakeAdo() as ado, FakeAsana() as asana:
        project = asana.add_project("P1")
        ado.records, ado.logs = TIMELINE, {7: "Error: the gate failed"}
        env = {**ado_env(ado), "ASANA_TOKEN": TOKEN, "ASANA_PROJECT": project, "ASANA_BASE": asana.url}
        assert ado_report_failure.main(["--ledger-dir", str(tmp_path)], env=env) == 0
        assert len(ado.items) == 1 and len(asana.tasks) == 1
        assert ado_report_failure.main(["--ledger-dir", str(tmp_path)], env=env) == 0
        assert len(ado.items) == 1 and len(asana.tasks) == 1


def test_the_pipeline_script_says_what_is_missing_and_a_bad_pat_is_a_failure_not_a_crash(tmp_path, capsys):
    assert ado_report_failure.main([], env={"BUILD_BUILDID": "1"}) == 1
    assert "ADO_PAT" in capsys.readouterr().err
    with FakeAdo() as server:
        env = {**ado_env(server), "ADO_PAT": "expired"}
        assert ado_report_failure.main(["--ledger-dir", str(tmp_path)], env=env) == 1
        assert "could not read the timeline" in capsys.readouterr().err


# ---------------------------------------------------------------- the gates as commands

def test_the_regression_gate_command_passes_fails_and_reports_unreadable_files(tmp_path, capsys):
    base = tmp_path / "base.json"
    cur = tmp_path / "cur.json"
    base.write_text(json.dumps({"ms": {"value": 100, "better": "lower", "tolerance_pct": 10}}), encoding="utf-8")
    cur.write_text(json.dumps({"ms": 105, "extra": 1}), encoding="utf-8")
    assert regression_gate.main(["--baseline", str(base), "--current", str(cur)]) == 0
    cur.write_text(json.dumps({"ms": 150}), encoding="utf-8")
    assert regression_gate.main(["--baseline", str(base), "--current", str(cur)]) == 1
    assert "REGRESSION: ms" in capsys.readouterr().out
    cur.write_text("not json", encoding="utf-8")
    assert regression_gate.main(["--baseline", str(base), "--current", str(cur)]) == 2
    assert regression_gate.main(["--baseline", str(tmp_path / "none.json"), "--current", str(cur)]) == 2


def test_the_measurement_writes_the_numbers_the_gate_reads_and_the_simulated_regression_trips_it(tmp_path):
    good, bad = tmp_path / "good.json", tmp_path / "bad.json"
    assert measure_orchestration.main(["--out", str(good)]) == 0
    assert measure_orchestration.main(["--out", str(bad), "--simulate-regression"]) == 0
    numbers = json.loads(good.read_text(encoding="utf-8"))
    assert numbers["fingerprint_stability_pct"] == 100.0 and numbers["distinct_failures_found"] == 4
    base = tmp_path / "base.json"
    base.write_text(json.dumps({"detector_ms_per_100k_rows": {"value": max(numbers["detector_ms_per_100k_rows"], 50), "better": "lower", "tolerance_pct": 300},
                                "fingerprint_stability_pct": {"value": 100.0, "better": "higher", "tolerance_pct": 1}, "distinct_failures_found": {"value": 4, "better": "higher", "tolerance_pct": 0}}))
    assert regression_gate.main(["--baseline", str(base), "--current", str(good)]) == 0
    assert regression_gate.main(["--baseline", str(base), "--current", str(bad)]) == 1


def test_the_gate_audit_command_exits_by_what_the_environment_has(monkeypatch, capsys):
    from app.orchestration.gates import APPROVAL_TYPE_ID
    good = {"id": 5, "type": {"id": APPROVAL_TYPE_ID}, "timeout": 60, "settings": {"approvers": [{"id": "x"}], "requesterCannotBeApprover": True}}
    with FakeAdo() as server:
        monkeypatch.setenv("ADO_PAT", PAT)
        base = ["--org-url", server.url, "--project", "demo"]
        server.checks = [good]
        assert audit_approval_gate.main(base + ["--environment-id", "4"]) == 0
        server.checks = [{**good, "settings": {"approvers": [{"id": "x"}], "requesterCannotBeApprover": False}}]
        assert audit_approval_gate.main(base + ["--environment-id", "4"]) == 1
        assert "approve their own run" in capsys.readouterr().out
        server.add_approval("a1", requester="someone@example.test")
        assert audit_approval_gate.main(base + ["--list-pending"]) == 0
        assert audit_approval_gate.main(base + ["--decide", "a1", "--status", "approved", "--comment", "ok"]) == 0
        assert server.approvals["a1"]["status"] == "approved"
        assert audit_approval_gate.main(base) == 2
        monkeypatch.delenv("ADO_PAT")
        assert audit_approval_gate.main(base + ["--environment-id", "4"]) == 2
