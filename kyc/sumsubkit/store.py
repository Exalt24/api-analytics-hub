"""SQLite store: applicants, one row per webhook delivery, and dead letters.

A delivery is claimed and applied in ONE transaction, so a crash between the two can never leave a
claimed delivery that changed nothing (the vendor's resend would then be dropped as a duplicate).
Raw webhook bodies are never stored: a dead letter keeps a hash and a size.
"""
from __future__ import annotations

import hashlib
import sqlite3
import threading
import time

SCHEMA = """
create table if not exists applicants (
  applicant_id text primary key,
  external_user_id text unique,
  level_name text,
  status text not null,
  review_answer text,
  reject_type text,
  event_ms text not null default '',
  updated_at real not null
);
create table if not exists deliveries (
  key text primary key,
  applicant_id text not null,
  type text not null,
  outcome text not null,
  received_at real not null
);
create table if not exists dead_letters (
  id integer primary key autoincrement,
  reason text not null,
  body_sha256 text not null,
  size integer not null,
  received_at real not null
);
"""


class Store:
    def __init__(self, path: str = ":memory:", clock=time.time):
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.lock = threading.Lock()
        self.clock = clock

    def record_created(self, applicant: dict, level_name: str | None = None) -> None:
        with self.lock:
            self.db.execute(
                "insert into applicants(applicant_id, external_user_id, level_name, status, updated_at) "
                "values (?,?,?,?,?) on conflict(applicant_id) do nothing",
                (applicant["id"], applicant.get("externalUserId"), level_name,
                 (applicant.get("review") or {}).get("reviewStatus", "init"), self.clock()))

    def get(self, applicant_id: str):
        with self.lock:
            row = self.db.execute("select * from applicants where applicant_id=?", (applicant_id,)).fetchone()
        return dict(row) if row else None

    def process(self, key: str, applicant_id: str, wtype: str, external_user_id: str | None,
                state: str | None, answer: str | None, reject_type: str | None, event_ms: str) -> str:
        """Claim the delivery and apply it. Returns applied, stale, duplicate or recorded."""
        with self.lock:
            self.db.execute("begin immediate")
            try:
                if self.db.execute("select 1 from deliveries where key=?", (key,)).fetchone():
                    self.db.execute("rollback")
                    return "duplicate"
                outcome = "recorded"
                if state is not None:
                    row = self.db.execute("select event_ms from applicants where applicant_id=?",
                                          (applicant_id,)).fetchone()
                    if row is None:
                        self.db.execute(
                            "insert into applicants(applicant_id, external_user_id, status, review_answer, "
                            "reject_type, event_ms, updated_at) values (?,?,?,?,?,?,?)",
                            (applicant_id, external_user_id, state, answer, reject_type, event_ms, self.clock()))
                        outcome = "applied"
                    elif event_ms < row["event_ms"]:
                        outcome = "stale"
                    else:
                        self.db.execute(
                            "update applicants set status=?, review_answer=?, reject_type=?, event_ms=?, "
                            "updated_at=? where applicant_id=?",
                            (state, answer, reject_type, event_ms, self.clock(), applicant_id))
                        outcome = "applied"
                self.db.execute("insert into deliveries(key, applicant_id, type, outcome, received_at) "
                                "values (?,?,?,?,?)", (key, applicant_id, wtype, outcome, self.clock()))
                self.db.execute("commit")
                return outcome
            except BaseException:
                self.db.execute("rollback")
                raise

    def dead_letter(self, reason: str, raw: bytes) -> None:
        with self.lock:
            self.db.execute("insert into dead_letters(reason, body_sha256, size, received_at) values (?,?,?,?)",
                            (reason, hashlib.sha256(raw).hexdigest(), len(raw), self.clock()))

    def dead_letters(self) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute("select * from dead_letters order by id")]

    def deliveries(self) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute("select * from deliveries order by received_at, key")]
