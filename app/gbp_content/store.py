"""The calendar, the review queue, the notification record and the action log, in one SQLite file.

SQLite, not the hub's Postgres, so the calendar runs from one command with no server. Every state change that must happen once is a single
conditional UPDATE, so two processes on the same file cannot both win it.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterator
from zoneinfo import ZoneInfo

from .drafting import Business, Offering

SCHEMA = """
CREATE TABLE IF NOT EXISTS business (key TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS post (
    id INTEGER PRIMARY KEY, business TEXT NOT NULL, day TEXT NOT NULL, text TEXT NOT NULL, drafted_by TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','approved','publishing','published','rejected','failed','missed')),
    approved_by TEXT, approved_at TEXT, attempt_at TEXT, attempt_token TEXT, remote_name TEXT UNIQUE, note TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS one_post_a_day ON post (business, day) WHERE status <> 'rejected';
CREATE TABLE IF NOT EXISTS review (
    name TEXT PRIMARY KEY, business TEXT NOT NULL, version TEXT NOT NULL, stars INTEGER NOT NULL, comment TEXT,
    status TEXT NOT NULL CHECK (status IN ('new','queued','escalated','replying','replied','closed')),
    reasons TEXT NOT NULL DEFAULT '[]', draft TEXT, ever_escalated INTEGER NOT NULL DEFAULT 0, failures INTEGER NOT NULL DEFAULT 0,
    replied_by TEXT, stored_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS notification (
    id INTEGER PRIMARY KEY, at TEXT NOT NULL, business TEXT NOT NULL, kind TEXT NOT NULL, ref TEXT NOT NULL, dedupe TEXT NOT NULL,
    reason TEXT NOT NULL, delivered_at TEXT, UNIQUE (kind, ref, dedupe));
CREATE TABLE IF NOT EXISTS action_log (id INTEGER PRIMARY KEY, at TEXT NOT NULL, business TEXT NOT NULL, ref TEXT NOT NULL, action TEXT NOT NULL, actor TEXT NOT NULL);
"""


class Store:
    def __init__(self, path: str | Path):
        self.db = sqlite3.connect(str(path), isolation_level=None, timeout=30.0)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    @contextmanager
    def tx(self) -> Iterator[None]:
        """A write transaction, so a check and the write that depends on it cannot be split by another process."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    def rows(self, sql: str, *args: Any) -> list[sqlite3.Row]:
        return self.db.execute(sql, args).fetchall()

    def one(self, sql: str, *args: Any) -> sqlite3.Row | None:
        return self.db.execute(sql, args).fetchone()

    def change(self, sql: str, *args: Any) -> bool:
        """True when the statement changed a row: the way a claim is won or lost."""
        return self.db.execute(sql, args).rowcount == 1

    # ------------------------------------------------------------------ businesses

    def add_business(self, business: Business) -> None:
        ZoneInfo(business.timezone)  # a misspelt zone is refused here, not in the middle of a publish run
        data = {"name": business.name, "location": business.location, "town": business.town, "timezone": business.timezone,
                "auto_reply_consent_by": business.auto_reply_consent_by, "offerings": [[o.name, o.detail] for o in business.offerings]}
        self.db.execute("INSERT INTO business (key, data) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET data = excluded.data",
                        (business.key, json.dumps(data)))

    def businesses(self) -> list[Business]:
        out = []
        for row in self.rows("SELECT key, data FROM business ORDER BY key"):
            data = json.loads(row["data"])
            offerings = tuple(Offering(*o) for o in data.pop("offerings"))
            out.append(Business(key=row["key"], offerings=offerings, **data))
        return out

    def business(self, key: str) -> Business:
        for business in self.businesses():
            if business.key == key:
                return business
        raise ValueError("no business %r is held" % key)

    # ------------------------------------------------------------------ records

    def log(self, now: datetime, business: str, ref: str, action: str, actor: str) -> None:
        self.db.execute("INSERT INTO action_log (at, business, ref, action, actor) VALUES (?, ?, ?, ?, ?)",
                        (now.isoformat(), business, ref, action, actor))

    def notify(self, now: datetime, business: str, kind: str, ref: str, reason: str, *, dedupe: str = "") -> None:
        """Record that a person must be told. The same kind, ref and dedupe key is recorded once. No review text goes in `reason`."""
        self.db.execute("INSERT OR IGNORE INTO notification (at, business, kind, ref, dedupe, reason) VALUES (?, ?, ?, ?, ?, ?)",
                        (now.isoformat(), business, kind, ref, dedupe, reason))

    def deliver(self, now: datetime, send: Callable[[dict], None]) -> int:
        """Hand each undelivered record to `send` (an email, a chat webhook). One that raises stays undelivered for the next run."""
        sent = 0
        for row in self.rows("SELECT id, at, business, kind, ref, reason FROM notification WHERE delivered_at IS NULL ORDER BY id"):
            try:
                send(dict(row))
            except Exception:  # noqa: BLE001 - a broken notifier must not stop the other records
                continue
            self.db.execute("UPDATE notification SET delivered_at = ? WHERE id = ?", (now.isoformat(), row["id"]))
            sent += 1
        return sent
