"""The small local store behind the receiver and the ticket flow: one SQLite file, standard library only.

Four tables. `hooks` holds each webhook's shared secret and where the handshake got to. `events` claims each Asana event exactly once and counts the tries, with a dead letter state after
`MAX_ATTEMPTS`. `tickets` maps a failure fingerprint to the task or work item made for it and holds a lease while a create is in flight. `audit` is append only: SQLite triggers refuse an
UPDATE or a DELETE, and every row carries the hash of the row before it, so `verify_audit()` finds an edit, a removal or a reorder after the fact.

A secret is stored as it came (it must be, to compute the HMAC) in a file the operator keeps private; it is never written to the audit trail or a log line.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable, Iterator

MAX_ATTEMPTS = 5
GENESIS = "0" * 64

SCHEMA = """
create table if not exists hooks (hook_id text primary key, secret text, state text not null, resource_gid text, created_at real not null);
create table if not exists events (event_key text primary key, hook_id text not null, status text not null, attempts integer not null default 0, last_error text, payload text not null, received_at real not null, lease_until real);
create table if not exists tickets (fingerprint text primary key, sink text not null, ref text, state text not null, occurrences integer not null default 1, first_seen real not null, last_seen real not null,
                                    last_comment_at real, lease_until real);
create table if not exists audit (id integer primary key autoincrement, ts real not null, actor text not null, action text not null, subject text not null, detail text not null, prev_hash text not null, hash text not null);
create trigger if not exists audit_no_update before update on audit begin select raise(abort, 'the audit trail is append only'); end;
create trigger if not exists audit_no_delete before delete on audit begin select raise(abort, 'the audit trail is append only'); end;
"""


def row_hash(prev: str, ts: float, actor: str, action: str, subject: str, detail: str) -> str:
    body = json.dumps([prev, ts, actor, action, subject, detail], separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


class Ledger:
    def __init__(self, path: str = ":memory:", *, clock: Callable[[], float] = time.time):
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._clock = clock
        self._db.executescript(SCHEMA)

    def close(self) -> None:
        self._db.close()

    @contextmanager
    def _writing(self) -> Iterator[None]:
        """A read and the write that depends on it, as one. The lock holds off this process; `begin immediate` holds off another one on the same file, which would
        otherwise read the same thing before either had written."""
        with self._lock:
            self._db.execute("begin immediate")
            try:
                yield
            except BaseException:
                self._db.execute("rollback")
                raise
            self._db.execute("commit")

    # -- audit
    def audit(self, actor: str, action: str, subject: str, detail: str = "") -> None:
        with self._writing():
            last = self._db.execute("select hash from audit order by id desc limit 1").fetchone()
            prev = last["hash"] if last else GENESIS
            ts = self._clock()
            self._db.execute("insert into audit (ts, actor, action, subject, detail, prev_hash, hash) values (?,?,?,?,?,?,?)",
                             (ts, actor, action, subject, detail[:500], prev, row_hash(prev, ts, actor, action, subject, detail[:500])))

    def audit_rows(self) -> list[sqlite3.Row]:
        with self._lock:
            return list(self._db.execute("select * from audit order by id"))

    def verify_audit(self) -> list[str]:
        """Problems found walking the chain; an empty list means every row links to the one before and none was edited."""
        problems: list[str] = []
        prev = GENESIS
        expected_id = 1
        for row in self.audit_rows():
            if row["id"] != expected_id:
                problems.append("row %d is missing before row %d" % (expected_id, row["id"]))
                expected_id = row["id"]
            if row["prev_hash"] != prev:
                problems.append("row %d does not link to the row before it" % row["id"])
            if row["hash"] != row_hash(row["prev_hash"], row["ts"], row["actor"], row["action"], row["subject"], row["detail"]):
                problems.append("row %d was edited" % row["id"])
            prev = row["hash"]
            expected_id += 1
        return problems

    # -- hooks
    def register_hook(self, hook_id: str, resource_gid: str | None = None) -> None:
        with self._lock:
            self._db.execute("insert or ignore into hooks (hook_id, secret, state, resource_gid, created_at) values (?, null, 'pending', ?, ?)", (hook_id, resource_gid, self._clock()))

    def hook(self, hook_id: str) -> sqlite3.Row | None:
        with self._lock:
            return self._db.execute("select * from hooks where hook_id = ?", (hook_id,)).fetchone()

    def set_hook_secret(self, hook_id: str, secret: str) -> None:
        with self._lock:
            self._db.execute("update hooks set secret = ?, state = 'established' where hook_id = ?", (secret, hook_id))

    def retire_hook(self, hook_id: str) -> None:
        with self._lock:
            self._db.execute("update hooks set state = 'retired' where hook_id = ?", (hook_id,))

    # -- events
    def claim_event(self, key: str, hook_id: str, payload: str, lease_seconds: float = 30.0) -> str:
        """'new' for a first sight, 'retry' for one that failed before (or whose worker died: the lease ran out), 'running' for one being handled right now (answer so that
        the sender tries again, since that run may still fail), 'duplicate' for one already done or dead lettered."""
        with self._writing():
            now = self._clock()
            row = self._db.execute("select status, lease_until from events where event_key = ?", (key,)).fetchone()
            if row is None:
                self._db.execute("insert into events (event_key, hook_id, status, attempts, payload, received_at, lease_until) values (?,?, 'running', 0, ?, ?, ?)",
                                 (key, hook_id, payload, now, now + lease_seconds))
                return "new"
            if row["status"] == "failed" or (row["status"] == "running" and (row["lease_until"] or 0) <= now):
                self._db.execute("update events set status = 'running', lease_until = ? where event_key = ?", (now + lease_seconds, key))
                return "retry"
            return "running" if row["status"] == "running" else "duplicate"

    def finish_event(self, key: str) -> None:
        with self._lock:
            self._db.execute("update events set status = 'done', last_error = null, lease_until = null where event_key = ?", (key,))

    def fail_event(self, key: str, error: str) -> str:
        """Count a failed try. Returns 'failed' while tries remain and 'dead' once MAX_ATTEMPTS is reached (the dead letter)."""
        with self._writing():
            row = self._db.execute("select attempts from events where event_key = ?", (key,)).fetchone()
            attempts = int(row["attempts"]) + 1
            status = "dead" if attempts >= MAX_ATTEMPTS else "failed"
            self._db.execute("update events set status = ?, attempts = ?, last_error = ?, lease_until = null where event_key = ?", (status, attempts, error[:300], key))
            return status

    def events(self, status: str | None = None) -> list[sqlite3.Row]:
        with self._lock:
            if status:
                return list(self._db.execute("select * from events where status = ? order by received_at", (status,)))
            return list(self._db.execute("select * from events order by received_at"))

    def requeue_dead(self, key: str) -> bool:
        """A person replays a dead letter: back to 'failed' with the count cleared, so it gets its tries again."""
        with self._lock:
            cur = self._db.execute("update events set status = 'failed', attempts = 0 where event_key = ? and status = 'dead'", (key,))
            return cur.rowcount == 1

    # -- tickets
    def ticket(self, fingerprint: str) -> sqlite3.Row | None:
        with self._lock:
            return self._db.execute("select * from tickets where fingerprint = ?", (fingerprint,)).fetchone()

    def ticket_by_ref(self, sink: str, ref: str) -> sqlite3.Row | None:
        with self._lock:
            return self._db.execute("select * from tickets where sink = ? and ref = ?", (sink, ref)).fetchone()

    def lease_ticket(self, fingerprint: str, sink: str, lease_seconds: float) -> bool:
        """Take the right to create the ticket for a fingerprint. False when another worker holds an unexpired lease, or the ticket already exists."""
        with self._writing():
            now = self._clock()
            row = self._db.execute("select * from tickets where fingerprint = ?", (fingerprint,)).fetchone()
            if row is None:
                self._db.execute("insert into tickets (fingerprint, sink, ref, state, occurrences, first_seen, last_seen, lease_until) values (?,?,null,'creating',1,?,?,?)",
                                 (fingerprint, sink, now, now, now + lease_seconds))
                return True
            if row["state"] == "creating" and (row["lease_until"] or 0) <= now:
                self._db.execute("update tickets set lease_until = ?, last_seen = ? where fingerprint = ?", (now + lease_seconds, now, fingerprint))
                return True
            return False

    def release_ticket(self, fingerprint: str) -> None:
        """Let go of a lease whose create was refused (nothing was made), so the next failure can try at once."""
        with self._lock:
            self._db.execute("delete from tickets where fingerprint = ? and state = 'creating' and ref is null", (fingerprint,))

    def forget_ticket(self, fingerprint: str) -> None:
        """The ticket was deleted at the vendor: drop the row so the next failure makes a new one."""
        with self._lock:
            self._db.execute("delete from tickets where fingerprint = ?", (fingerprint,))

    def ticket_created(self, fingerprint: str, ref: str) -> None:
        with self._lock:
            now = self._clock()
            self._db.execute("update tickets set ref = ?, state = 'open', lease_until = null, last_seen = ?, last_comment_at = ? where fingerprint = ?", (ref, now, now, fingerprint))

    def ticket_seen_again(self, fingerprint: str, *, commented: bool, reopened: bool = False) -> int:
        with self._writing():
            now = self._clock()
            self._db.execute("update tickets set occurrences = occurrences + 1, last_seen = ?, state = case when ? then 'open' else state end,"
                             " last_comment_at = case when ? then ? else last_comment_at end where fingerprint = ?", (now, 1 if reopened else 0, 1 if commented else 0, now, fingerprint))
            return int(self._db.execute("select occurrences from tickets where fingerprint = ?", (fingerprint,)).fetchone()["occurrences"])

    def set_ticket_state(self, fingerprint: str, state: str) -> None:
        with self._lock:
            self._db.execute("update tickets set state = ? where fingerprint = ?", (state, fingerprint))

    def tickets(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._db.execute("select * from tickets order by first_seen")]
