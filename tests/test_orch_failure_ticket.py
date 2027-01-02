"""Failure to ticket: fingerprints, redaction, the flow against the Asana and Azure DevOps stand-ins, and a simulator of seeded worlds.

The simulator plays a pipeline that fails over and over with noisy logs while people close tickets, answers to creates are lost, the ledger is wiped, and the clock moves. After EVERY step it checks:
  * never more than one ticket per fingerprint in the vendor system, whatever was lost or wiped;
  * a failure that came back leaves its ticket OPEN (a closed one is reopened, not duplicated);
  * (comment spacing under a fast failing pipeline has its own test, at the end);
  * every call that was not told to `defer` leaves a ticket behind it, and an OutcomeUnknown happens only when the answer was in fact lost.
"""
from __future__ import annotations

import random
import threading
import sqlite3
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.connectors.ado_fake import FakeAdo, PAT  # noqa: E402
from app.connectors.asana_fake import FakeAsana, TOKEN  # noqa: E402
from app.orchestration.ado import AdoClient  # noqa: E402
from app.orchestration.asana import AsanaClient  # noqa: E402
from app.orchestration.errors import AuthError, OutcomeUnknown  # noqa: E402
from app.orchestration.failure_ticket import (AdoSink, AsanaSink, FailureReport, FailureTicketFlow, error_lines, fingerprint, normalise, redact, tag_for)  # noqa: E402
from app.orchestration.ledger import GENESIS, Ledger, row_hash  # noqa: E402

LOGS = {
    "tests": "##[section]Starting: Run tests\n2026-12-01T10:{m:02d}:{s:02d}.1234567Z collected {n} items\n2026-12-01T10:{m:02d}:{s:02d}Z FAILED tests/test_x.py::test_a - AssertionError: expected 3 got {n}\n"
             "2026-12-01T10:{m:02d}:{s:02d}Z Error: Process completed with exit code 1.\n##[error]Bash exited with code '1'. run C:\\agent\\_work\\{n}\\s\\tests",
    "deploy": "2026-12-01T11:{m:02d}:{s:02d}Z Deploying build {n} to prod\n2026-12-01T11:{m:02d}:{s:02d}Z ERROR connection timeout after {n} ms to 10.0.0.{n}\nTraceback (most recent call last):\n  File \"/agent/_work/{n}/deploy.py\", line 9\nTimeoutError",
    "lint": "lint started {n}\nfatal: ruff found {n} problems in module src/{n}.py\n",
}


def log(kind: str, rng: random.Random) -> str:
    return LOGS[kind].format(m=rng.randint(0, 59), s=rng.randint(0, 59), n=rng.randint(10, 9999))


def report(kind: str, rng: random.Random, run: int = 1) -> FailureReport:
    return FailureReport("web-ci", kind, str(run), "https://example.test/runs/%d" % run, log(kind, rng), "main")


# ---------------------------------------------------------------- fingerprints and redaction

@pytest.mark.parametrize("seed", range(80))
def test_noisy_variants_of_one_failure_share_a_fingerprint_and_different_failures_do_not(seed):
    rng = random.Random(seed)
    prints = {kind: {fingerprint(report(kind, rng, run)) for run in range(1, 12)} for kind in LOGS}
    assert all(len(p) == 1 for p in prints.values()), prints
    assert len({next(iter(p)) for p in prints.values()}) == len(LOGS)


def test_the_same_error_in_another_stage_or_pipeline_is_another_ticket():
    rng = random.Random(1)
    a = report("tests", rng)
    assert fingerprint(a) != fingerprint(FailureReport("web-ci", "other-stage", "1", "u", a.log_text))
    assert fingerprint(a) != fingerprint(FailureReport("api-ci", a.stage, "1", "u", a.log_text))


def test_a_different_error_message_is_a_different_fingerprint():
    a = FailureReport("p", "s", "1", "u", "Error: database is locked")
    b = FailureReport("p", "s", "1", "u", "Error: disk is full")
    assert fingerprint(a) != fingerprint(b)


def test_only_the_error_lines_count_so_extra_chatter_does_not_change_the_fingerprint():
    a = FailureReport("p", "s", "1", "u", "Error: boom")
    b = FailureReport("p", "s", "1", "u", "downloading...\nstep 4 ok\nError: boom\nuploading logs\n")
    assert fingerprint(a) == fingerprint(b)
    assert error_lines("a\nb\nc") == ["a", "b", "c"]


@pytest.mark.parametrize("first, second", [
    ("3f2b9c1a-7d4e-4a1b-9c2d-8a1234567890", "a81c04de-12bf-4c7a-b3e9-5d0f9a2e41c7"),   # a cloud's correlation id
    ("01HZX3KQ7RM2VCF8T9WNPABCDE", "01HZY8BMQ4SGTDK2RXWVFHJNZA"),                       # a ULID
    ("req_8sKd93jfLqPz72mXcVbN", "req_Qm4TnB6vYc81LsWdGhJk"),                           # a vendor's request id
])
def test_an_id_that_changes_on_every_run_does_not_open_another_ticket(first, second):
    line = "##[error]The client does not have authorization to write. Correlation ID: %s"
    a = FailureReport("web-ci", "deploy", "1", "u", line % first)
    b = FailureReport("web-ci", "deploy", "2", "u", line % second)
    assert fingerprint(a) == fingerprint(b), (normalise(line % first), normalise(line % second))
    assert fingerprint(a) != fingerprint(FailureReport("web-ci", "deploy", "3", "u", "##[error]The disk is full. Correlation ID: %s" % first))


def test_normalise_removes_what_changes_from_run_to_run():
    assert normalise("2026-12-01T10:11:12.99Z build 4821 sha 1a2b3c4d5e at C:\\agent\\_work\\9\\s") == "<ts> build <n> sha <hex> at <path>"


def test_redaction_removes_tokens_and_secrets_but_keeps_the_error():
    text = "Authorization: Bearer abcdefghijklmnop1234\npassword=hunter22\nPAT: xyz123\nkey " + "A" * 44 + "\nError: it broke"
    out = redact(text)
    assert "abcdefghijklmnop1234" not in out and "hunter22" not in out and "xyz123" not in out and "A" * 44 not in out
    assert "Error: it broke" in out


@pytest.mark.parametrize("line", [
    "DB_PASSWORD=Sunflower-2027", "PGPASSWORD=Sunflower-2027", "AWS_SECRET_ACCESS_KEY=Sunflower-2027", "client_secret=Sunflower-2027", "GITHUB_TOKEN=Sunflower-2027",
    "ADO_PAT: Sunflower-2027", "clientSecretValue = Sunflower-2027", "DATABASE_URL=postgres://app:" + "Sunflower-2027@db.internal.invalid:5432/shop",
    "cloning https://x-access-token:" + "Sunflower-2027@github.invalid/acme/shop.git", "remote https://Sunflower-2027@github.invalid/acme/shop.git",
    '{"password": "Sunflower-2027", "user": "app"}', '{"password": "a long Sunflower-2027 phrase"}', "password='two words Sunflower-2027'",
    "Authorization: Basic Sunflower-2027", "Proxy-Authorization: token Sunflower-2027", "docker login --password Sunflower-2027 registry.invalid",
    "GET https://store.invalid/c?sv=2025&sig=Sunflower-2027", "Set-Cookie: session=Sunflower-2027; Path=/",
])
def test_a_secret_under_any_of_its_names_does_not_reach_the_ticket(line):
    out = redact("Error: migrate failed\n" + line)
    assert "Sunflower-2027" not in out, out
    assert "Error: migrate failed" in out


@pytest.mark.parametrize("line", [
    "PATH=/usr/local/bin:/usr/bin", "AccessDenied: not authorized to perform secretsmanager:GetSecretValue", "InvalidTokenError: signature has expired",
    "TokenExpiredError: jwt expired", "tests/test_password.py:14: AssertionError", "error: 3 tokens: 5 expected", "fetching https://registry.invalid:8443/v2/app@sha256",
    "git@github.invalid:acme/shop.git ssh://git@github.invalid/acme/shop",
])
def test_redaction_leaves_the_words_that_say_what_went_wrong(line):
    assert redact(line) == line


# ---------------------------------------------------------------- the flow against each vendor

class Rig:
    """A vendor stand-in, its sink, and the ways a person or the network can disturb it."""

    def __init__(self, kind: str):
        self.kind = kind
        if kind == "asana":
            self.server = FakeAsana().__enter__()
            self.project = self.server.add_project("P1")
            self.client = AsanaClient(TOKEN, self.server.url, sleep=lambda s: None)
            self.sink = AsanaSink(self.client, self.project)
        else:
            self.server = FakeAdo().__enter__()
            self.client = AdoClient(self.server.url, PAT, sleep=lambda s: None)
            self.sink = AdoSink(self.client, "demo")
        self.clock = {"t": 10_000.0}
        self.ledger = Ledger(clock=lambda: self.clock["t"])
        self.flow = self.make_flow()

    def make_flow(self):
        return FailureTicketFlow(self.ledger, self.sink, comment_gap=600.0, clock=lambda: self.clock["t"])

    def close(self):
        self.server.__exit__(None, None, None)

    def tickets_for(self, fp: str) -> list[str]:
        if self.kind == "asana":
            return [g for g, t in self.server.tasks.items() if "[%s]" % tag_for(fp) in t["name"]]
        return [str(i) for i, it in self.server.items.items() if tag_for(fp) in [x.strip() for x in str(it["fields"].get("System.Tags", "")).split(";")]]

    def is_closed(self, ref: str) -> bool:
        if self.kind == "asana":
            return bool(self.server.tasks[ref]["completed"])
        return self.server.items[int(ref)]["fields"]["System.State"] == "Closed"

    def human_closes(self, ref: str) -> None:
        if self.kind == "asana":
            self.server.tasks[ref]["completed"] = True
        else:
            self.server.items[int(ref)]["fields"]["System.State"] = "Closed"

    def comments(self, ref: str) -> list[str]:
        if self.kind == "asana":
            return [s["text"] for s in self.server.stories.get(ref, [])]
        return list(self.server.history.get(int(ref), []))

    def lose_next_answer(self) -> None:
        self.server.lose_answers = 1


@pytest.fixture(params=["asana", "azure-devops"])
def rig(request):
    r = Rig(request.param)
    yield r
    r.close()


def test_the_first_failure_creates_one_ticket_with_a_redacted_cut_log(rig):
    rng = random.Random(3)
    rep = FailureReport("web-ci", "tests", "41", "https://example.test/runs/41", "Error: boom\n" + "step output line\n" * 900 + "Authorization: Bearer abcdefghijklmnop1234\n")
    out = rig.flow.handle(rep)
    assert out.action == "created" and out.occurrences == 1
    assert rig.tickets_for(out.fingerprint) == [out.ref]
    body = rig.server.tasks[out.ref]["notes"] if rig.kind == "asana" else rig.server.items[int(out.ref)]["fields"]["System.Description"]
    assert "abcdefghijklmnop1234" not in body and len(body) < 4500 and "Fingerprint: " + out.fingerprint in body


def test_the_same_failure_again_comments_once_per_gap_and_counts_in_between(rig):
    rng = random.Random(4)
    first = rig.flow.handle(report("tests", rng, 1))
    rig.clock["t"] += 10
    again = rig.flow.handle(report("tests", rng, 2))
    assert again.action == "counted" and again.ref == first.ref and again.occurrences == 2
    rig.clock["t"] += 700
    later = rig.flow.handle(report("tests", rng, 3))
    assert later.action == "commented" and later.occurrences == 3
    assert len(rig.tickets_for(first.fingerprint)) == 1 and len(rig.comments(first.ref)) == 1


def test_a_closed_ticket_is_reopened_when_the_same_failure_comes_back(rig):
    rng = random.Random(5)
    first = rig.flow.handle(report("deploy", rng, 1))
    rig.human_closes(first.ref)
    back = rig.flow.handle(report("deploy", rng, 2))
    assert back.action == "reopened" and back.ref == first.ref and not rig.is_closed(first.ref)
    assert "Reopened" in rig.comments(first.ref)[-1] and len(rig.tickets_for(first.fingerprint)) == 1


def test_a_different_failure_is_a_second_ticket(rig):
    rng = random.Random(6)
    a, b = rig.flow.handle(report("tests", rng)), rig.flow.handle(report("lint", rng))
    assert a.ref != b.ref and a.fingerprint != b.fingerprint


def test_a_lost_answer_to_a_create_is_not_a_second_ticket_once_the_lease_has_run_out(rig):
    rng = random.Random(7)
    rig.lose_next_answer()
    with pytest.raises(OutcomeUnknown):
        rig.flow.handle(report("tests", rng, 1))
    fp = fingerprint(report("tests", random.Random(7), 1))
    assert len(rig.tickets_for(fp)) == 1, "the ticket was made before the answer was lost"
    soon = rig.flow.handle(report("tests", rng, 2))
    assert soon.action == "deferred" and len(rig.tickets_for(fp)) == 1
    rig.clock["t"] += 31
    adopted = rig.flow.handle(report("tests", rng, 3))
    assert adopted.action in ("commented", "counted") and len(rig.tickets_for(fp)) == 1 and adopted.ref == rig.tickets_for(fp)[0]
    assert "adopted_existing_ticket" in [r["action"] for r in rig.ledger.audit_rows()]


def test_a_wiped_ledger_adopts_the_ticket_the_sink_already_has(rig):
    rng = random.Random(8)
    first = rig.flow.handle(report("tests", rng, 1))
    rig.ledger = Ledger(clock=lambda: rig.clock["t"])
    rig.flow = rig.make_flow()
    again = rig.flow.handle(report("tests", rng, 2))
    assert again.ref == first.ref and len(rig.tickets_for(first.fingerprint)) == 1


def test_an_adopted_ticket_that_a_person_closed_is_reopened(rig):
    rng = random.Random(9)
    first = rig.flow.handle(report("tests", rng, 1))
    rig.human_closes(first.ref)
    rig.ledger = Ledger(clock=lambda: rig.clock["t"])
    rig.flow = rig.make_flow()
    again = rig.flow.handle(report("tests", rng, 2))
    assert again.action == "reopened" and not rig.is_closed(first.ref)


def test_a_refused_create_lets_go_of_the_lease_so_the_next_failure_can_try_at_once():
    with FakeAsana() as server:
        project = server.add_project("P1")
        ledger = Ledger()
        bad = FailureTicketFlow(ledger, AsanaSink(AsanaClient("wrong", server.url, sleep=lambda s: None), project))
        rng = random.Random(10)
        with pytest.raises(AuthError):
            bad.handle(report("tests", rng))
        assert ledger.tickets() == []
        good = FailureTicketFlow(ledger, AsanaSink(AsanaClient(TOKEN, server.url, sleep=lambda s: None), project))
        assert good.handle(report("tests", rng)).action == "created"


def test_the_occurrence_count_is_written_to_an_asana_custom_field_when_one_is_given():
    with FakeAsana() as server:
        project = server.add_project("P1")
        client = AsanaClient(TOKEN, server.url, sleep=lambda s: None)
        flow = FailureTicketFlow(Ledger(), AsanaSink(client, project, occurrence_field_gid="777"), comment_gap=0)
        rng = random.Random(11)
        out = flow.handle(report("tests", rng, 1))
        flow.handle(report("tests", rng, 2))
        flow.handle(report("tests", rng, 3))
        assert server.tasks[out.ref]["custom_fields"] == {"777": 3}


# ---------------------------------------------------------------- the simulator

def run_world(seed: int, kind: str) -> None:
    rng = random.Random(seed)
    rig = Rig(kind)
    try:
        kinds = rng.sample(list(LOGS), rng.randint(1, 3))
        lost_pending = False
        run = 0
        for _ in range(rng.randint(10, 45)):
            step = rng.choices(["fail", "close", "lose", "wipe", "tick", "bigtick"], weights=[10, 3, 2, 1, 3, 1])[0]
            if step == "tick":
                rig.clock["t"] += rng.randint(1, 120)
            elif step == "bigtick":
                rig.clock["t"] += rng.randint(600, 4000)
            elif step == "close":
                refs = [r for k in kinds for r in rig.tickets_for(fingerprint(report(k, random.Random(0))))]
                if refs:
                    rig.human_closes(rng.choice(refs))
            elif step == "lose":
                rig.lose_next_answer()
                lost_pending = True
            elif step == "wipe":
                rig.ledger = Ledger(clock=lambda: rig.clock["t"])
                rig.flow = rig.make_flow()
            else:
                run += 1
                k = rng.choice(kinds)
                rep = report(k, rng, run)
                fp = fingerprint(rep)
                try:
                    out = rig.flow.handle(rep)
                except OutcomeUnknown:
                    assert lost_pending, "OutcomeUnknown with no lost answer"
                    out = None
                lost_pending = rig.server.lose_answers > 0
                if out is not None and out.action != "deferred":
                    refs = rig.tickets_for(fp)
                    assert len(refs) == 1, "a failure that was handled left no ticket, or two"
                    if out.action in ("created", "reopened", "commented", "counted"):
                        assert not rig.is_closed(refs[0]), "the failure came back and its ticket was left closed"
            for k in kinds:
                fp = fingerprint(report(k, random.Random(0)))
                assert len(rig.tickets_for(fp)) <= 1, "more than one ticket for one fingerprint"
        # the audit chain is intact whatever was wiped, lost or reopened (comment spacing has its own test above)
        assert rig.ledger.verify_audit() == []
    finally:
        rig.close()


@pytest.mark.parametrize("kind", ["asana", "azure-devops"])
@pytest.mark.parametrize("seed", range(60))
def test_seeded_worlds_never_duplicate_a_ticket_and_always_reopen(seed, kind):
    run_world(seed, kind)


def test_comment_spacing_is_enforced_by_the_flow_under_a_fast_failing_pipeline(rig):
    rng = random.Random(12)
    first = rig.flow.handle(report("tests", rng, 0))
    stamps: list[float] = []
    for i in range(1, 80):
        rig.clock["t"] += 30
        before = len(rig.comments(first.ref))
        rig.flow.handle(report("tests", rng, i))
        if len(rig.comments(first.ref)) > before:
            stamps.append(rig.clock["t"])
    assert len(stamps) >= 2 and all(b - a >= 600 for a, b in zip(stamps, stamps[1:]))
    assert len(rig.tickets_for(first.fingerprint)) == 1


def test_a_long_pipeline_name_still_makes_a_title_a_tracker_will_take():
    long = FailureReport("release-" + "x" * 200, "publish-" + "y" * 100, "7", "https://example.test/runs/7", "boom", "main")
    title = FailureTicketFlow(None, None)._title(long, fingerprint(long))
    assert len(title) == 240 and title.startswith("[")


def test_a_comment_whose_answer_is_lost_is_counted_and_not_written_again_within_the_gap():
    class Sink:
        name = "memory"
        comments, lose = [], False

        def create(self, title, body, fingerprint):
            return "T-1"

        def find(self, fingerprint):
            return None

        def is_closed(self, ref):
            return False

        def comment(self, ref, text):
            self.comments.append(text)
            if self.lose:
                self.lose = False
                raise OutcomeUnknown("the answer was lost")

    now = [0.0]
    sink = Sink()
    flow = FailureTicketFlow(Ledger(":memory:", clock=lambda: now[0]), sink, comment_gap=600.0, clock=lambda: now[0])
    run = lambda n: FailureReport("build", "test", str(n), "https://ci.invalid/%d" % n, "ERROR: assertion failed in checkout")
    assert flow.handle(run(1)).action == "created"
    sink.lose, now[0] = True, 1000.0
    with pytest.raises(OutcomeUnknown):
        flow.handle(run(2))
    now[0] = 1060.0
    third = flow.handle(run(3))
    assert (third.action, third.occurrences, len(sink.comments)) == ("counted", 3, 1)


def test_a_ticket_a_person_deleted_is_filed_again(rig):
    rep = FailureReport("web-ci", "tests", "41", "https://example.test/runs/41", "Error: boom")
    first = rig.flow.handle(rep)
    if rig.kind == "asana":
        del rig.server.tasks[first.ref]
        rig.server.projects[rig.project].remove(first.ref)  # a deleted task leaves its project too
    else:
        del rig.server.items[int(first.ref)]
    again = rig.flow.handle(rep)
    assert again.action == "created" and again.ref != first.ref and rig.tickets_for(again.fingerprint) == [again.ref]
    assert "ticket_gone" in [row["action"] for row in rig.ledger.audit_rows()]


# ---------------------------------------------------------------- two jobs on one ledger file

@pytest.mark.parametrize("call, theirs", [
    (lambda ledger: ledger.lease_ticket("fp1", "asana", 30.0),
     "insert into tickets (fingerprint, sink, ref, state, occurrences, first_seen, last_seen, lease_until) values ('fp1','asana',null,'creating',1,0,0,9e12)"),
    (lambda ledger: ledger.claim_event("ev1", "hook", "{}"),
     "insert into events (event_key, hook_id, status, attempts, payload, received_at, lease_until) values ('ev1','hook','running',0,'{}',0,9e12)"),
], ids=["lease", "event"])
def test_a_second_job_waits_for_the_first_to_finish_writing_before_it_looks(tmp_path, call, theirs):
    ledger = Ledger(str(tmp_path / "ledger.db"))
    other = sqlite3.connect(str(tmp_path / "ledger.db"), isolation_level=None)
    other.execute("begin immediate")
    other.execute(theirs)
    got: list = []
    worker = threading.Thread(target=lambda: got.append(call(ledger)))
    worker.start()
    worker.join(timeout=0.5)
    other.execute("commit")
    worker.join(timeout=10)
    other.close()
    ledger.close()
    assert got in ([False], ["running"]), "the second job saw what the first had written, and did not crash on it"


def test_two_jobs_writing_the_audit_trail_do_not_break_its_chain(tmp_path):
    path = str(tmp_path / "ledger.db")
    ledger, first = Ledger(path, clock=lambda: 1.0), Ledger(path, clock=lambda: 1.0)
    first._db.execute("begin immediate")
    first._db.execute("insert into audit (ts, actor, action, subject, detail, prev_hash, hash) values (1.0,'a','b','c','',?,?)", (GENESIS, row_hash(GENESIS, 1.0, "a", "b", "c", "")))
    worker = threading.Thread(target=lambda: ledger.audit("flow", "ticket_created", "fp1"))
    worker.start()
    worker.join(timeout=0.5)
    first._db.execute("commit")
    worker.join(timeout=10)
    assert len(ledger.audit_rows()) == 2 and ledger.verify_audit() == []
    first.close()
    ledger.close()
