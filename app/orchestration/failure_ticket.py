"""Failure to ticket: a pipeline failure log goes in, ONE deduplicated ticket comes out, in Asana or in Azure DevOps Boards.

The rules, each pinned by a test and a mutation guard:

  * The same failure is the same ticket. `fingerprint` hashes the pipeline, the stage and the error lines of the log with everything that changes from run to run (timestamps, hashes, run
    numbers, temp paths, counts) removed. A different error in the same stage is a different ticket.
  * A repeat adds a comment to the open ticket and never a second ticket. Comments are spaced (`comment_gap`) so a pipeline that fails every minute leaves one comment per gap, not a flood;
    the occurrence count is kept either way.
  * A ticket a person closed and the same failure coming back REOPENS that ticket with a comment, so the history stays in one place.
  * A create whose answer never arrived (OutcomeUnknown) leaves the fingerprint in the `creating` state. The next call looks for the ticket by the fingerprint tag the sink put in it before it
    creates again, so a lost answer cannot become two tickets. Two workers on one fingerprint take a lease: the second one is told `deferred`.
  * The log is redacted before it leaves the machine (bearer tokens, `key=value` secrets, long token-like strings) and cut to `max_log_chars`.
"""
from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass
from typing import Any, Callable, Protocol

from .errors import ApiError, OutcomeUnknown
from .ledger import Ledger

LEASE_SECONDS = 30.0
ERROR_LINE = re.compile(r"error|fail|exception|traceback|fatal|assert|denied|timeout|timed out|exit code", re.I)

_NORMALISERS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?"), "<ts>"),
    # ids made anew on every run: a GUID (its four character groups are too short for the hex rule), and any long run of letters mixed with digits
    (re.compile(r"\b[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}\b"), "<id>"),
    (re.compile(r"\b[0-9a-fA-F]{7,}\b"), "<hex>"),
    (re.compile(r"(?<![A-Za-z0-9])(?=[A-Za-z0-9]*[0-9])(?=[A-Za-z0-9]*[A-Za-z])[A-Za-z0-9]{20,}(?![A-Za-z0-9])"), "<id>"),
    (re.compile(r"[A-Za-z]:\\[^\s'\"]+|/(?:home|tmp|var|agent|work|runner|_work)[^\s'\"]*"), "<path>"),
    (re.compile(r"\d+"), "<n>"),
    (re.compile(r"\s+"), " "),
]

#: A name that holds one of these is a secret's name, whatever stands before it (DB_PASSWORD, GITHUB_TOKEN, client_secret) or after it (AWS_SECRET_ACCESS_KEY,
#: clientSecretValue). `secretsmanager` is another word, and `InvalidTokenError` is the name of what went wrong.
_NAMED = (r"[\w.-]*(?:token|secret|password|passwd|pwd|passphrase|api[_-]?key|access[_-]?key|private[_-]?key)(?:(?-i:[A-Z])[\w-]*|[_\d-][\w-]*)?"
          r"(?<!error)(?<!exception)(?<!warning)")
#: Short words that count only as a whole part of a name: PAT and ADO_PAT, never PATH.
_SHORT = r"[\w.-]*(?<![A-Za-z])(?:pat|sig|signature|cookie)(?![A-Za-z])[\w-]*"
#: A quoted value whole, spaces and all; otherwise up to the next space.
_VALUE = r"(?:\"(?:[^\"\\\r\n]|\\.)*\"|'[^'\r\n]*'|\S+)"

_SECRETS: list[tuple[re.Pattern[str], str]] = [
    # the credential after Basic, token and the rest, not only the word that says which kind it is
    (re.compile(r"(?i)(authorization(?:\\?[\"'])?\s*[=:]\s*(?:\\?[\"'])?(?:(?:basic|bearer|token|apikey)\s+)?)(?!(?:basic|bearer|token|apikey)\s)[^\s\"'\\,}]+"), r"\1<redacted>"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}"), "Bearer <redacted>"),
    # the password in an address (between the colon and the at sign), and a token standing alone where the user goes
    (re.compile(r"(?i)(?<![a-z0-9+.-])([a-z][a-z0-9+.-]*://[^\s/:@\"']*:)[^\s/\"']+(?=@)"), r"\1<redacted>"),
    (re.compile(r"(?i)(?<![a-z0-9+.-])([a-z][a-z0-9+.-]*://)[^\s/:@\"']{12,}(?=@)"), r"\1<redacted>"),
    (re.compile(r"(?i)(?<![\w.-])((?:%s|%s)(?:\\?[\"'])?\s*[=:]\s*)%s" % (_NAMED, _SHORT, _VALUE)), r"\1<redacted>"),
    # a command line flag takes its value after a space
    (re.compile(r"(?i)(?<![\w-])(--(?:password|passwd|token|secret|client-secret|api-key)\s+)(?!-)%s" % _VALUE), r"\1<redacted>"),
    (re.compile(r"\b[A-Za-z0-9+/_-]{40,}={0,2}"), "<redacted>"),
]


@dataclass(frozen=True)
class FailureReport:
    pipeline: str
    stage: str
    run_id: str
    run_url: str
    log_text: str
    branch: str = ""


@dataclass(frozen=True)
class Outcome:
    action: str  # created | commented | reopened | counted | deferred
    fingerprint: str
    ref: str | None
    occurrences: int


def error_lines(log: str, limit: int = 20) -> list[str]:
    lines = [ln.strip() for ln in log.splitlines() if ln.strip()]
    hits = [ln for ln in lines if ERROR_LINE.search(ln)]
    return (hits or lines)[-limit:]


def normalise(line: str) -> str:
    for pattern, repl in _NORMALISERS:
        line = pattern.sub(repl, line)
    return line.strip().lower()


def fingerprint(report: FailureReport) -> str:
    material = "\n".join([report.pipeline.strip().lower(), report.stage.strip().lower()] + [normalise(ln) for ln in error_lines(report.log_text)])
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:12]


def redact(text: str) -> str:
    for pattern, repl in _SECRETS:
        text = pattern.sub(repl, text)
    return text


def tag_for(fp: str) -> str:
    return "fp-" + fp


class Sink(Protocol):
    name: str

    def create(self, title: str, body: str, fingerprint: str) -> str: ...
    def comment(self, ref: str, text: str) -> None: ...
    def find(self, fingerprint: str) -> tuple[str, bool] | None:
        """(ref, closed) of a ticket already carrying this fingerprint, or None."""
    def is_closed(self, ref: str) -> bool: ...
    def reopen(self, ref: str) -> None: ...


class FailureTicketFlow:
    def __init__(self, ledger: Ledger, sink: Sink, *, comment_gap: float = 600.0, max_log_chars: int = 3000, clock: Callable[[], float] = time.time):
        self.ledger, self.sink, self.comment_gap, self.max_log_chars, self.clock = ledger, sink, comment_gap, max_log_chars, clock

    def _title(self, report: FailureReport, fp: str) -> str:
        return ("[%s] %s failed in %s [%s]" % (tag_for(fp), report.pipeline, report.stage, report.run_id))[:240]

    def _body(self, report: FailureReport, fp: str) -> str:
        log = redact(report.log_text)
        if len(log) > self.max_log_chars:
            log = "... (cut)\n" + log[-self.max_log_chars:]
        return "Pipeline: %s\nStage: %s\nBranch: %s\nRun: %s (%s)\nFingerprint: %s\n\nLast log lines:\n%s" % (
            report.pipeline, report.stage, report.branch or "-", report.run_id, report.run_url, fp, log)

    def handle(self, report: FailureReport, *, gone: str | None = None) -> Outcome:
        """`gone` is a reference the vendor just said does not exist, so a search index that still lists it cannot hand it back."""
        fp = fingerprint(report)
        row = self.ledger.ticket(fp)
        if row is not None and row["state"] in ("open", "closed"):
            return self._repeat(report, fp, row)
        if not self.ledger.lease_ticket(fp, self.sink.name, LEASE_SECONDS):
            row = self.ledger.ticket(fp)
            if row is not None and row["state"] in ("open", "closed"):
                return self._repeat(report, fp, row)
            return Outcome("deferred", fp, None, row["occurrences"] if row else 0)
        # We hold the lease. A ticket may already exist from a create whose answer was lost, or from a ledger that was lost: look by the fingerprint tag first.
        try:
            found = self.sink.find(fp)
            if found is not None and found[0] == gone:
                found = None
            if found is None:
                ref = self.sink.create(self._title(report, fp), self._body(report, fp), fp)
        except OutcomeUnknown:
            self.ledger.audit("flow", "create_outcome_unknown", fp, self.sink.name)
            raise
        except Exception:
            # A refusal (a bad token, a 400) made nothing, so the lease is let go and the next failure may try at once.
            self.ledger.release_ticket(fp)
            raise
        if found is not None:
            ref, closed = found
            self.ledger.ticket_created(fp, ref)
            self.ledger.audit("flow", "adopted_existing_ticket", fp, "%s %s" % (self.sink.name, ref))
            if closed:
                self.ledger.set_ticket_state(fp, "closed")
            return self._repeat(report, fp, self.ledger.ticket(fp))
        self.ledger.ticket_created(fp, ref)
        self.ledger.audit("flow", "ticket_created", fp, "%s %s" % (self.sink.name, ref))
        return Outcome("created", fp, ref, 1)

    def _repeat(self, report: FailureReport, fp: str, row: Any) -> Outcome:
        ref = row["ref"]
        now = self.clock()
        reopened = False
        gone = getattr(self.sink, "gone", lambda exc: exc.status == 404)
        try:
            if row["state"] == "closed" or self.sink.is_closed(ref):
                self.sink.reopen(ref)
                reopened = True
        except ApiError as exc:
            if not gone(exc):
                raise
            # A person deleted the ticket and nothing told the ledger: forget it, so this failure looks for the tag and creates again.
            self.ledger.forget_ticket(fp)
            self.ledger.audit("flow", "ticket_gone", fp, "%s %s" % (self.sink.name, ref))
            return self.handle(report, gone=ref)
        due = reopened or row["last_comment_at"] is None or now - row["last_comment_at"] >= self.comment_gap
        if due:
            note = ("Failed again in run %s (%s)." % (report.run_id, report.run_url)) if not reopened else (
                "Reopened: the same failure came back in run %s (%s)." % (report.run_id, report.run_url))
            try:
                self.sink.comment(ref, note)
            except OutcomeUnknown:
                # it may be on the ticket: counted and held to the gap like one that answered, or a lost answer writes it twice
                self.ledger.ticket_seen_again(fp, commented=True, reopened=reopened)
                self.ledger.audit("flow", "comment_outcome_unknown", fp, "%s %s" % (self.sink.name, ref))
                raise
        count = self.ledger.ticket_seen_again(fp, commented=due, reopened=reopened)
        counter = getattr(self.sink, "count", None)
        if counter is not None:
            counter(ref, count)
        action = "reopened" if reopened else ("commented" if due else "counted")
        self.ledger.audit("flow", "ticket_" + action, fp, "%s %s occurrence %d" % (self.sink.name, ref, count))
        return Outcome(action, fp, ref, count)


class AsanaSink:
    name = "asana"

    def __init__(self, client: Any, project_gid: str, *, occurrence_field_gid: str | None = None):
        self.client, self.project_gid, self.occurrence_field_gid = client, project_gid, occurrence_field_gid

    def create(self, title: str, body: str, fingerprint: str) -> str:
        task = self.client.create_task(title, project_gid=self.project_gid, notes=body)
        return task["gid"]

    def comment(self, ref: str, text: str) -> None:
        self.client.add_comment(ref, text)

    def find(self, fingerprint: str) -> tuple[str, bool] | None:
        tag = "[%s]" % tag_for(fingerprint)
        for task in self.client.iter_project_tasks(self.project_gid, "name,completed"):
            if tag in (task.get("name") or ""):
                return task["gid"], bool(task.get("completed"))
        return None

    def is_closed(self, ref: str) -> bool:
        return bool(self.client.get_task(ref, "completed").get("completed"))

    def reopen(self, ref: str) -> None:
        self.client.update_task(ref, completed=False)

    def count(self, ref: str, occurrences: int) -> None:
        if self.occurrence_field_gid:
            self.client.set_custom_field(ref, self.occurrence_field_gid, occurrences)


class AdoSink:
    name = "azure-devops"

    def __init__(self, client: Any, project: str, *, work_item_type: str = "Bug", open_state: str = "Active", closed_states: tuple[str, ...] = ("Closed", "Resolved", "Done", "Removed")):
        self.client, self.project, self.type, self.open_state, self.closed_states = client, project, work_item_type, open_state, closed_states

    def create(self, title: str, body: str, fingerprint: str) -> str:
        item = self.client.create_work_item(self.project, self.type, title, body.replace("\n", "<br>"), tags=[tag_for(fingerprint)])
        return str(item["id"])

    def comment(self, ref: str, text: str) -> None:
        self.client.add_history(int(ref), text)

    def find(self, fingerprint: str) -> tuple[str, bool] | None:
        hit = self.client.find_by_tag(self.project, tag_for(fingerprint))
        if hit is None:
            return None
        return str(hit["id"]), hit["state"] in self.closed_states

    def is_closed(self, ref: str) -> bool:
        return self.client.get_work_item(int(ref))["fields"]["System.State"] in self.closed_states

    def reopen(self, ref: str) -> None:
        self.client.set_state(int(ref), self.open_state)
