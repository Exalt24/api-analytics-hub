"""Failure to ticket on Jira: the same flow and rules as for Asana, Linear and Azure DevOps, with a Jira sink (the fingerprint is a LABEL) against the stand-in server.

The simulator plays a pipeline that fails over and over with noisy logs while people close, move, reopen and delete issues, answers to creates are lost, the ledger is wiped, the search index lags,
the workflow changes what it offers and the webhook sometimes tells the ledger about a change and sometimes does not. After EVERY step it checks:
  * never more than one issue per fingerprint label in Jira, whatever was lost, wiped or closed;
  * a failure that came back leaves its issue OPEN;
  * every call that was not told to `defer` leaves an issue behind it, and an OutcomeUnknown happens only when the answer was in fact lost;
  * the audit chain verifies at the end.
"""
from __future__ import annotations

import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.connectors.jira_fake import EMAIL, STATUSES, TOKEN, FakeJira, text_of  # noqa: E402
from app.orchestration.errors import AuthError, OutcomeUnknown  # noqa: E402
from app.orchestration.failure_ticket import FailureReport, FailureTicketFlow, fingerprint, tag_for  # noqa: E402
from app.orchestration.jira import JiraClient, JiraSink  # noqa: E402
from app.orchestration.jira_webhook import JiraResolutionHandler  # noqa: E402
from app.orchestration.ledger import Ledger  # noqa: E402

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
        self.server = FakeJira().__enter__()
        self.client = JiraClient(self.server.url, EMAIL, TOKEN, sleep=lambda s: None)
        self.sink = JiraSink(self.client, "OPS")
        self.clock = {"t": 10_000.0}
        self.ledger = Ledger(clock=lambda: self.clock["t"])
        self.flow = self.make_flow()

    def make_flow(self):
        return FailureTicketFlow(self.ledger, self.sink, comment_gap=600.0, clock=lambda: self.clock["t"])

    def close(self):
        self.server.__exit__(None, None, None)

    def issues_for(self, fp: str) -> list[str]:
        return self.server.issues_with_label(tag_for(fp))

    def event(self, ref: str, kind: str = "jira:issue_updated", with_status: bool = True) -> None:
        """What the webhook would do for a change a person made: hand the event to the handler that keeps the ledger in step."""
        JiraResolutionHandler(self.ledger, self.client)(self.server.issue_event(ref, kind, with_status=with_status))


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
    words = text_of(issue["description"])
    assert "[%s]" % tag_for(out.fingerprint) in issue["summary"] and issue["labels"] == [tag_for(out.fingerprint)]
    assert "hunter2hunter2" not in words and "abcdefghijklmnop12345" not in words and "<redacted>" in words and len(words) < 3500


def test_a_repeat_comments_on_the_same_issue_and_a_finished_one_is_moved_back_and_commented(rig):
    rng = random.Random(2)
    first = rig.flow.handle(report("tests", rng, 1))
    rig.clock["t"] += 700
    assert rig.flow.handle(report("tests", rng, 2)).action == "commented"
    (ref,) = rig.issues_for(first.fingerprint)
    rig.server.set_status(ref, "Done")
    again = rig.flow.handle(report("tests", rng, 3))
    assert again.action == "reopened" and rig.server.issues[ref]["status"] == "To Do"
    assert rig.server.issues[ref]["comments"][-1].startswith("Reopened:") and len(rig.issues_for(first.fingerprint)) == 1


def test_a_lost_ledger_finds_the_issue_again_by_its_fingerprint_label_even_when_it_is_done(rig):
    rng = random.Random(3)
    first = rig.flow.handle(report("deploy", rng))
    (ref,) = rig.issues_for(first.fingerprint)
    rig.server.set_status(ref, "Done")
    rig.ledger = Ledger(clock=lambda: rig.clock["t"])
    rig.flow = rig.make_flow()
    out = rig.flow.handle(report("deploy", rng, 2))
    assert out.action == "reopened" and out.ref == ref and len(rig.server.issues) == 1


def test_a_lost_create_answer_is_followed_by_a_look_and_not_by_a_second_issue(rig):
    rng = random.Random(4)
    rep = report("lint", rng)
    rig.server.lose_answers = 1
    with pytest.raises(OutcomeUnknown):
        rig.flow.handle(rep)
    assert rig.flow.handle(rep).action == "deferred"
    rig.clock["t"] += 31
    out = rig.flow.handle(rep)
    assert out.action in ("commented", "counted") and len(rig.server.issues) == 1


def test_a_deleted_issue_nobody_reported_is_forgotten_and_a_new_one_is_made(rig):
    rng = random.Random(5)
    first = rig.flow.handle(report("tests", rng))
    rig.server.delete(first.ref)
    rig.clock["t"] += 700
    out = rig.flow.handle(report("tests", rng, 2))
    assert out.action == "created" and out.ref != first.ref and rig.issues_for(first.fingerprint) == [out.ref]


def test_a_search_index_that_still_lists_a_deleted_issue_does_not_hand_it_back(rig):
    rng = random.Random(6)
    first = rig.flow.handle(report("tests", rng))

    class StaleFind(JiraSink):
        def find(self, fp):
            return first.ref, False

    rig.sink = StaleFind(rig.client, "OPS")
    rig.flow = rig.make_flow()
    rig.server.delete(first.ref)
    out = rig.flow.handle(report("tests", rng, 2))
    assert out.action == "created" and out.ref != first.ref


def test_a_revoked_token_makes_nothing_and_lets_go_of_the_lease(rig):
    rng = random.Random(7)
    bad = JiraSink(JiraClient(rig.server.url, EMAIL, "revoked", sleep=lambda s: None), "OPS")
    flow = FailureTicketFlow(rig.ledger, bad, clock=lambda: rig.clock["t"])
    with pytest.raises(AuthError):
        flow.handle(report("tests", rng))
    assert not rig.server.issues and rig.flow.handle(report("tests", rng)).action == "created"


def test_the_handler_marks_the_ledger_closed_or_open_reads_the_status_when_the_event_has_none_and_forgets_a_deleted_issue(rig):
    rng = random.Random(8)
    out = rig.flow.handle(report("tests", rng))
    ref, fp = out.ref, out.fingerprint
    rig.server.set_status(ref, "Done")
    rig.event(ref)
    assert rig.ledger.ticket(fp)["state"] == "closed"
    rig.server.set_status(ref, "In Progress")
    rig.event(ref, with_status=False)
    assert rig.ledger.ticket(fp)["state"] == "open"
    rig.server.set_status(ref, "Done")
    rig.event(ref, with_status=False)
    assert rig.ledger.ticket(fp)["state"] == "closed", "an event with no status is looked up, never assumed open"
    rig.server.set_status(ref, "In Progress")
    rig.event(ref)
    rig.server.set_status(ref, "Done")
    rig.event(ref, "jira:issue_created")
    assert rig.ledger.ticket(fp)["state"] == "open"
    rig.event(ref, "jira:issue_deleted")
    assert rig.ledger.ticket(fp) is None


@pytest.mark.parametrize("seed", range(20))
def test_many_random_days_never_make_a_second_issue_for_one_failure(seed):
    rng = random.Random(seed)
    rig = Rig()
    try:
        lost_total = deleted = 0
        for step in range(60):
            rig.clock["t"] += rng.choice([1, 40, 700, 4000])
            if rig.server.issues and rng.random() < 0.3:
                ref = rng.choice(sorted(rig.server.issues))
                if rng.random() < 0.12:
                    rig.server.delete(ref)
                    deleted += 1
                    if rng.random() < 0.5:
                        rig.event(ref, "jira:issue_deleted")
                else:
                    rig.server.set_status(ref, rng.choice(sorted(STATUSES)))
                    if rng.random() < 0.6:
                        rig.event(ref, with_status=rng.random() < 0.8)
            if rng.random() < 0.08:
                rig.ledger = Ledger(clock=lambda: rig.clock["t"])
                rig.flow = rig.make_flow()
                rig.clock["t"] += 31
            rig.server.workflow["Done"] = rng.choice([["11", "21"], ["21"], ["11"]])
            kind = rng.choice(sorted(LOGS))
            rep = report(kind, rng, step)
            fp = fingerprint(rep)
            lose = rng.random() < 0.15
            rig.server.lose_answers = 1 if lose else 0
            try:
                out = rig.flow.handle(rep)
            except OutcomeUnknown:
                assert lose, "seed %d step %d: unknown outcome with no lost answer" % (seed, step)
                lost_total += 1
                out = None
            finally:
                rig.server.lose_answers = 0
            assert all(len(rig.issues_for(fingerprint(report(k, random.Random(0))))) <= 1 for k in LOGS), "seed %d step %d: two issues for one failure" % (seed, step)
            if out is not None and out.action != "deferred":
                (ref,) = rig.issues_for(fp)
                assert out.ref == ref and rig.server.issues[ref]["status"] != "Done", "seed %d step %d: %s left it finished" % (seed, step, out.action)
        assert rig.ledger.verify_audit() == []
    finally:
        rig.close()
