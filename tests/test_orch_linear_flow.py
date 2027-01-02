"""Failure to ticket on Linear: the same flow, the same rules and the same simulator as for Asana and Azure DevOps, with a Linear sink (the fingerprint is a LABEL) against the stand-in server.

The simulator plays a pipeline that fails over and over with noisy logs while people close, cancel, rename and delete issues, answers to creates are lost, the ledger is wiped and the clock moves,
and the webhook sometimes tells the ledger about a closing and sometimes does not. After EVERY step it checks:
  * never more than one issue per fingerprint label in Linear, whatever was lost, wiped, renamed or closed;
  * a failure that came back leaves its issue OPEN (a closed or canceled one is moved back to the team's first unstarted status, not duplicated);
  * every call that was not told to `defer` leaves an issue behind it, and an OutcomeUnknown happens only when the answer was in fact lost;
  * the audit chain verifies at the end.
"""
from __future__ import annotations

import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.connectors.linear_fake import FakeLinear, KEY  # noqa: E402
from app.orchestration.errors import AuthError, OutcomeUnknown  # noqa: E402
from app.orchestration.failure_ticket import FailureReport, FailureTicketFlow, fingerprint, tag_for  # noqa: E402
from app.orchestration.ledger import Ledger  # noqa: E402
from app.orchestration.linear import LinearApiError, LinearClient, LinearSink  # noqa: E402
from app.orchestration.linear_webhook import LinearResolutionHandler  # noqa: E402

LOGS = {
    "tests": "2026-12-01T10:{m:02d}:{s:02d}Z collected {n} items\n2026-12-01T10:{m:02d}:{s:02d}Z FAILED tests/test_x.py::test_a - AssertionError: expected 3 got {n}\nError: Process completed with exit code 1.",
    "deploy": "2026-12-01T11:{m:02d}:{s:02d}Z Deploying build {n} to prod\n2026-12-01T11:{m:02d}:{s:02d}Z ERROR connection timeout after {n} ms to 10.0.0.{n}\nTimeoutError",
    "lint": "lint started {n}\nfatal: ruff found {n} problems in module src/{n}.py\n",
}


def report(kind: str, rng: random.Random, run: int = 1) -> FailureReport:
    text = LOGS[kind].format(m=rng.randint(0, 59), s=rng.randint(0, 59), n=rng.randint(10, 9999))
    return FailureReport("web-ci", kind, str(run), "https://example.test/runs/%d" % run, text, "main")


class Rig:
    def __init__(self):
        self.server = FakeLinear().__enter__()
        self.client = LinearClient(KEY, self.server.url + "/graphql", sleep=lambda s: None)
        self.sink = LinearSink(self.client, "team-1")
        self.clock = {"t": 10_000.0}
        self.ledger = Ledger(clock=lambda: self.clock["t"])
        self.flow = self.make_flow()

    def make_flow(self):
        return FailureTicketFlow(self.ledger, self.sink, comment_gap=600.0, clock=lambda: self.clock["t"])

    def close(self):
        self.server.__exit__(None, None, None)

    def issues_for(self, fp: str) -> list[str]:
        return self.server.issues_with_label(tag_for(fp))

    def event(self, ref: str, action: str = "update") -> None:
        """What the webhook would do for a change a person made: hand the event to the handler that keeps the ledger in step."""
        LinearResolutionHandler(self.ledger, self.client)(self.server.issue_event(ref, action))


@pytest.fixture
def rig():
    r = Rig()
    yield r
    r.close()


def test_the_first_failure_creates_one_issue_with_the_fingerprint_label_and_a_redacted_cut_log(rig):
    rng = random.Random(1)
    rep = report("tests", rng)
    rep = FailureReport(rep.pipeline, rep.stage, rep.run_id, rep.run_url, rep.log_text + "\nAuthorization: Bearer abcdefghijklmnop12345 token=hunter2hunter2\n" + "x" * 5000, "main")
    out = rig.flow.handle(rep)
    assert out.action == "created" and out.occurrences == 1
    (ref,) = rig.issues_for(out.fingerprint)
    issue = rig.server.issues[ref]
    assert "[%s]" % tag_for(out.fingerprint) in issue["title"]
    assert "hunter2hunter2" not in issue["description"] and "abcdefghijklmnop12345" not in issue["description"] and "<redacted>" in issue["description"]
    assert len(issue["description"]) < 3500 and [rig.server.labels[i]["name"] for i in issue["labelIds"]] == [tag_for(out.fingerprint)]


def test_the_same_failure_again_comments_once_per_gap_and_counts_in_between(rig):
    rng = random.Random(2)
    first = rig.flow.handle(report("tests", rng, 1))
    assert rig.flow.handle(report("tests", rng, 2)).action == "counted"
    rig.clock["t"] += 601
    again = rig.flow.handle(report("tests", rng, 3))
    assert again.action == "commented" and again.occurrences == 3 and again.ref == first.ref
    assert len(rig.server.comments[first.ref]) == 1 and len(rig.server.issues) == 1


@pytest.mark.parametrize("closed_as", ["Done", "Canceled", "Duplicate"])
def test_a_closed_or_canceled_issue_is_reopened_into_todo_when_the_same_failure_comes_back(rig, closed_as):
    rng = random.Random(3)
    first = rig.flow.handle(report("tests", rng, 1))
    rig.server.human_sets_state(first.ref, closed_as)
    again = rig.flow.handle(report("tests", rng, 2))
    assert again.action == "reopened" and again.ref == first.ref
    assert rig.server.issues[first.ref]["stateId"] == rig.server.state_named("Todo")["id"]
    assert "Reopened" in rig.server.comments[first.ref][-1]["body"] and len(rig.server.issues) == 1


def test_a_ticket_the_webhook_marked_closed_is_reopened_without_reading_the_state(rig):
    rng = random.Random(4)
    first = rig.flow.handle(report("tests", rng, 1))
    rig.server.human_sets_state(first.ref, "Done")
    rig.event(first.ref)
    assert rig.ledger.ticket(first.fingerprint)["state"] == "closed"
    before = len([r for r in rig.server.requests if b"query Issue(" in r.body])
    assert rig.flow.handle(report("tests", rng, 2)).action == "reopened"
    assert len([r for r in rig.server.requests if b"query Issue(" in r.body]) == before


def test_a_different_failure_is_a_second_issue_with_its_own_label(rig):
    rng = random.Random(5)
    a, b = rig.flow.handle(report("tests", rng)), rig.flow.handle(report("lint", rng))
    assert a.ref != b.ref and a.fingerprint != b.fingerprint and len(rig.server.labels) == 2


def test_a_lost_answer_to_a_create_is_not_a_second_issue_once_the_lease_has_run_out(rig):
    rng = random.Random(6)
    rig.server.lose_answers, rig.server.lose_on = 1, "CreateIssue"
    with pytest.raises(OutcomeUnknown):
        rig.flow.handle(report("tests", rng, 1))
    fp = fingerprint(report("tests", random.Random(6), 1))
    assert len(rig.issues_for(fp)) == 1, "the issue was made before the answer was lost"
    assert rig.flow.handle(report("tests", rng, 2)).action == "deferred"
    rig.clock["t"] += 31
    adopted = rig.flow.handle(report("tests", rng, 3))
    assert adopted.action in ("commented", "counted") and len(rig.issues_for(fp)) == 1 and adopted.ref == rig.issues_for(fp)[0]
    assert "adopted_existing_ticket" in [r["action"] for r in rig.ledger.audit_rows()]


def test_a_lost_answer_to_the_label_create_is_not_a_second_label_or_issue(rig):
    rng = random.Random(7)
    rig.server.lose_answers = 1  # the first mutation is the label
    with pytest.raises(OutcomeUnknown):
        rig.flow.handle(report("tests", rng, 1))
    assert len(rig.server.labels) == 1 and rig.server.issues == {}
    rig.clock["t"] += 31
    assert rig.flow.handle(report("tests", rng, 2)).action == "created"
    assert len(rig.server.labels) == 1 and len(rig.server.issues) == 1


def test_a_wiped_ledger_adopts_the_issue_by_its_label_even_after_a_person_renamed_it(rig):
    rng = random.Random(8)
    first = rig.flow.handle(report("tests", rng, 1))
    rig.server.issues[first.ref]["title"] = "renamed by a person: nothing of the tag left"
    rig.ledger = Ledger(clock=lambda: rig.clock["t"])
    rig.flow = rig.make_flow()
    again = rig.flow.handle(report("tests", rng, 2))
    assert again.ref == first.ref and len(rig.server.issues) == 1


def test_an_adopted_issue_that_a_person_closed_is_reopened(rig):
    rng = random.Random(9)
    first = rig.flow.handle(report("tests", rng, 1))
    rig.server.human_sets_state(first.ref, "Canceled")
    rig.ledger = Ledger(clock=lambda: rig.clock["t"])
    rig.flow = rig.make_flow()
    assert rig.flow.handle(report("tests", rng, 2)).action == "reopened" and not rig.server.is_closed(first.ref)


def test_a_refused_create_lets_go_of_the_lease_so_the_next_failure_can_try_at_once():
    with FakeLinear() as server:
        ledger = Ledger()
        bad = FailureTicketFlow(ledger, LinearSink(LinearClient("lin_api_wrong", server.url + "/graphql", sleep=lambda s: None), "team-1"))
        rng = random.Random(10)
        with pytest.raises(AuthError):
            bad.handle(report("tests", rng))
        assert ledger.tickets() == []
        good = FailureTicketFlow(ledger, LinearSink(LinearClient(KEY, server.url + "/graphql", sleep=lambda s: None), "team-1"))
        assert good.handle(report("tests", rng)).action == "created"


def test_an_issue_deleted_in_linear_is_forgotten_by_the_remove_event_and_the_next_failure_makes_a_new_one(rig):
    rng = random.Random(11)
    first = rig.flow.handle(report("tests", rng, 1))
    rig.event(first.ref, "remove")  # the event says what the ledger needs; deleting the issue itself comes with it
    del rig.server.issues[first.ref]
    out = rig.flow.handle(report("tests", rng, 2))
    assert out.action == "created" and out.ref != first.ref and len(rig.server.issues) == 1


def test_an_issue_deleted_in_linear_with_no_event_is_filed_again(rig):
    rng = random.Random(12)
    first = rig.flow.handle(report("tests", rng, 1))
    rig.clock["t"] += 700
    del rig.server.issues[first.ref]
    out = rig.flow.handle(report("tests", rng, 2))
    assert out.action == "created" and out.ref != first.ref and len(rig.server.issues) == 1
    assert "ticket_gone" in [row["action"] for row in rig.ledger.audit_rows()]


@pytest.mark.parametrize("message, gone", [("Entity not found: Issue", True), ("Entity not found: IssueLabel", False), ("Entity not found: WorkflowState", False),
                                           ("Argument Validation Error", False)])
def test_only_a_missing_issue_counts_as_a_deleted_ticket(message, gone):
    assert LinearSink.gone(None, LinearApiError(200, [message], ["INPUT_ERROR"])) is gone


def test_comment_spacing_is_enforced_by_the_flow_under_a_fast_failing_pipeline(rig):
    rng = random.Random(13)
    first = rig.flow.handle(report("tests", rng, 0))
    stamps: list[float] = []
    for i in range(1, 80):
        rig.clock["t"] += 30
        before = len(rig.server.comments[first.ref])
        rig.flow.handle(report("tests", rng, i))
        if len(rig.server.comments[first.ref]) > before:
            stamps.append(rig.clock["t"])
    assert len(stamps) >= 2 and all(b - a >= 600 for a, b in zip(stamps, stamps[1:])) and len(rig.issues_for(first.fingerprint)) == 1


# ---------------------------------------------------------------- the simulator

def run_world(seed: int) -> None:
    rng = random.Random(seed)
    rig = Rig()
    try:
        kinds = rng.sample(list(LOGS), rng.randint(1, 3))
        fps = {k: fingerprint(report(k, random.Random(0))) for k in kinds}
        lost_pending, run = False, 0
        for _ in range(rng.randint(10, 45)):
            step = rng.choices(["fail", "close", "cancel", "rename", "lose", "wipe", "tick", "bigtick"], weights=[10, 3, 1, 1, 2, 1, 3, 1])[0]
            refs = [r for k in kinds for r in rig.issues_for(fps[k])]
            if step == "tick":
                rig.clock["t"] += rng.randint(1, 120)
            elif step == "bigtick":
                rig.clock["t"] += rng.randint(600, 4000)
            elif step in ("close", "cancel") and refs:
                ref = rng.choice(refs)
                rig.server.human_sets_state(ref, "Done" if step == "close" else rng.choice(["Canceled", "Duplicate"]))
                if rng.random() < 0.5:
                    rig.event(ref)  # the webhook arrived; otherwise the flow reads the state itself
            elif step == "rename" and refs:
                rig.server.issues[rng.choice(refs)]["title"] = "renamed %d" % rng.randint(0, 99)
            elif step == "lose":
                rig.server.lose_answers = 1
                lost_pending = True
            elif step == "wipe":
                rig.ledger = Ledger(clock=lambda: rig.clock["t"])
                rig.flow = rig.make_flow()
            elif step == "fail":
                run += 1
                k = rng.choice(kinds)
                rep = report(k, rng, run)
                try:
                    out = rig.flow.handle(rep)
                except OutcomeUnknown:
                    assert lost_pending, "OutcomeUnknown with no lost answer"
                    out = None
                lost_pending = rig.server.lose_answers > 0
                if out is not None and out.action != "deferred":
                    found = rig.issues_for(fps[k])
                    assert len(found) == 1, "a failure that was handled left no issue, or two"
                    assert not rig.server.is_closed(found[0]), "the failure came back and its issue was left closed"
            for k in kinds:
                assert len(rig.issues_for(fps[k])) <= 1, "more than one issue for one fingerprint"
            assert len(rig.server.labels) <= len(kinds), "a label was made twice or for nothing"
        assert rig.ledger.verify_audit() == []
    finally:
        rig.close()


@pytest.mark.parametrize("seed", range(80))
def test_seeded_worlds_never_duplicate_an_issue_and_always_reopen(seed):
    run_world(seed)
