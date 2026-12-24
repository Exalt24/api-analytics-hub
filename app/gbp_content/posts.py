"""The content calendar: draft, approve, publish on the date, once.

    draft --approve(person)--> approved --claim--> publishing --> published
      ^                          |                     |
      +------- edit -------------+                     +--> (no answer) stays publishing until a later run has listed the profile

ONCE. The create call has no idempotency key, so three things stand in for one:
1. the claim is one conditional UPDATE, saved before the request is sent, so two runs cannot both send;
2. a row left in `publishing` (no answer, or the process died) is settled by listing the profile: the same text there is adopted, not sent again,
   and nothing is sent again until `SETTLE` has passed since the attempt;
3. before any send, a post already on the profile with the same or very similar text stops it.
What is left: a post Google accepted and still did not list `SETTLE` later would be sent a second time. No page says how long listing can take.
"""
from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Callable
from zoneinfo import ZoneInfo

from app.connectors.base import AuthExpired, AuthRevoked, ConnectorError, RateLimited, UpstreamBroken

from .drafting import Drafter
from .guard import post_problems, same_text, too_close
from .posts_client import LocalPostsClient, OutcomeUnknown, RemotePost
from .store import Store

SETTLE = timedelta(minutes=15)
#: An approved post this many days past its date still goes (a job that did not run one day); an older one is marked missed.
GRACE_DAYS = 1
DRAFT_ATTEMPTS = 40


def _ignored(store: Store) -> list[str]:
    return [term for b in store.businesses() for term in (b.name, b.town)]


def _other_texts(store: Store) -> list[str]:
    """Every text a new one is compared with: all businesses, rejected drafts too (so a rejected draft is not proposed again)."""
    return [r["text"] for r in store.rows("SELECT text FROM post")]


def plan(store: Store, drafter: Drafter, business_key: str, start: date, *, days: int = 30) -> tuple[list[int], list[date]]:
    """A draft for each of `days` dates that has none. Returns (new post ids, dates for which no acceptable draft was found)."""
    business = store.business(business_key)
    made: list[int] = []
    gaps: list[date] = []
    for offset in range(days):
        day = start + timedelta(days=offset)
        if _has_post(store, business_key, day):
            continue
        for attempt in range(DRAFT_ATTEMPTS):
            draft = drafter.post(business, day, attempt)  # outside the write lock: a model can take seconds
            if post_problems(draft.text):
                continue
            with store.tx():
                if _has_post(store, business_key, day):
                    break
                if too_close(draft.text, _other_texts(store), _ignored(store)) is None:
                    cursor = store.db.execute("INSERT INTO post (business, day, text, drafted_by) VALUES (?, ?, ?, ?)",
                                              (business_key, day.isoformat(), draft.text, draft.by))
                    made.append(cursor.lastrowid)
                    break
        else:
            gaps.append(day)
    return made, gaps


def _has_post(store: Store, business_key: str, day: date) -> bool:
    return store.one("SELECT 1 FROM post WHERE business = ? AND day = ? AND status <> 'rejected'", business_key, day.isoformat()) is not None


def _get(store: Store, post_id: int):
    row = store.one("SELECT * FROM post WHERE id = ?", post_id)
    if row is None:
        raise ValueError("there is no post %s" % post_id)
    return row


def _person(by: str) -> str:
    if not by or not by.strip():
        raise ValueError("name the person doing this")
    return by.strip()


def _check_text(store: Store, post_id: int, text: str) -> None:
    problems = post_problems(text)
    if problems:
        raise ValueError("; ".join(problems))
    # A rejected draft is not on anybody's profile, so it does not block a person's own text.
    others = [r["text"] for r in store.rows("SELECT text FROM post WHERE id <> ? AND status <> 'rejected'", post_id)]
    twin = too_close(text, others, _ignored(store))
    if twin is not None:
        raise ValueError("too close to another post: %r" % twin)


def approve(store: Store, post_id: int, by: str, *, now: datetime) -> None:
    person = _person(by)
    with store.tx():
        row = _get(store, post_id)
        if row["status"] != "draft":
            raise ValueError("post %d is %s; only a draft is approved" % (post_id, row["status"]))
        _check_text(store, post_id, row["text"])
        store.db.execute("UPDATE post SET status = 'approved', approved_by = ?, approved_at = ?, note = NULL WHERE id = ?",
                         (person, now.isoformat(), post_id))
        store.log(now, row["business"], "post/%d" % post_id, "approved", person)


def edit(store: Store, post_id: int, text: str, by: str, *, now: datetime) -> None:
    """Change the words. An approval was of the old words, so the post goes back to draft."""
    person = _person(by)
    with store.tx():
        row = _get(store, post_id)
        if row["status"] in ("publishing", "published", "rejected"):
            raise ValueError("post %d is %s and cannot be edited" % (post_id, row["status"]))
        _check_text(store, post_id, text)
        store.db.execute("UPDATE post SET text = ?, status = 'draft', approved_by = NULL, approved_at = NULL, note = NULL, drafted_by = 'person' WHERE id = ?",
                         (text, post_id))
        store.log(now, row["business"], "post/%d" % post_id, "edited", person)


def reject(store: Store, post_id: int, by: str, *, now: datetime, reason: str = "") -> None:
    person = _person(by)
    with store.tx():
        row = _get(store, post_id)
        if row["status"] in ("publishing", "published"):
            raise ValueError("post %d is %s and cannot be rejected" % (post_id, row["status"]))
        store.db.execute("UPDATE post SET status = 'rejected', approved_by = NULL, note = ? WHERE id = ?", (reason or None, post_id))
        store.log(now, row["business"], "post/%d" % post_id, "rejected", person)


@dataclass
class PublishReport:
    published: list[int] = field(default_factory=list)
    #: Found on the profile already and recorded, without sending.
    adopted: list[int] = field(default_factory=list)
    #: Sent or possibly sent, with no answer: a later run settles these.
    unconfirmed: list[int] = field(default_factory=list)
    held: list[int] = field(default_factory=list)
    missed: list[int] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


class _Run:
    def __init__(self, store: Store, client: LocalPostsClient, business: str, now: datetime, report: PublishReport):
        self.store, self.client, self.business, self.now, self.report = store, client, business, now, report
        self.live: list[RemotePost] = []

    def tell(self, kind: str, row, reason: str) -> None:
        """Once per post, wording and reason: a post reworded and refused again is told again."""
        words = hashlib.sha256(row["text"].encode("utf-8")).hexdigest()[:16]
        self.store.notify(self.now, self.business, kind, "post/%d" % row["id"], reason, dedupe="%s %s" % (words, reason))

    def unclaimed(self) -> list[RemotePost]:
        taken = {r["remote_name"] for r in self.store.rows("SELECT remote_name FROM post WHERE remote_name IS NOT NULL")}
        return [p for p in self.live if p.name not in taken]

    def record(self, row, remote: RemotePost, was: str, token: str | None, bucket: list[int]) -> None:
        """Save what the profile holds for this post."""
        status = "failed" if remote.state == "REJECTED" else "published"
        if not self.store.change("UPDATE post SET status = ?, remote_name = ?, note = ? WHERE id = ? AND status = ? AND attempt_token IS ?",
                                 status, remote.name, "Google rejected the post" if status == "failed" else None, row["id"], was, token):
            return
        if status == "failed":
            self.tell("post_rejected", row, "Google rejected the post under its content policy")
            return
        bucket.append(row["id"])
        self.store.log(self.now, self.business, "post/%d" % row["id"], "published as " + remote.name, "publisher")

    def settled_by_profile(self, row, was: str, token: str | None) -> bool:
        """True when the profile already answers for this row: the same text is adopted, a near copy holds it for a person."""
        others = self.unclaimed()
        twin = next((p for p in others if same_text(p.summary, row["text"])), None)
        if twin is not None:
            self.record(row, twin, was, token, self.report.adopted)
            return True
        ignore = _ignored(self.store)
        if too_close(row["text"], [p.summary for p in others if p.state != "REJECTED"], ignore) is not None:
            reason = "the profile already holds a post very like this one"
            if self.store.change("UPDATE post SET status = 'failed', note = ? WHERE id = ? AND status = ? AND attempt_token IS ?",
                                 reason, row["id"], was, token):
                self.report.held.append(row["id"])
                self.tell("post_held", row, reason)
            return True
        return False


async def publish_due(store: Store, client_for: Callable[..., LocalPostsClient], *, now: datetime,
                      settle: timedelta = SETTLE, grace_days: int = GRACE_DAYS) -> PublishReport:
    """Publish every approved post whose date has come, in each business's own time zone. Safe to run again, and from two places."""
    now = now.astimezone(timezone.utc)
    report = PublishReport()
    for business in store.businesses():
        today = now.astimezone(ZoneInfo(business.timezone)).date()
        key = business.key
        if not store.one("SELECT 1 FROM post WHERE business = ? AND (status IN ('publishing','published') OR (status = 'approved' AND day <= ?))",
                         key, today.isoformat()):
            continue
        run = _Run(store, client_for(business), key, now, report)
        try:
            run.live = await run.client.posts()
            await _publish_business(run, today, settle, grace_days)
        except ConnectorError as exc:
            report.errors.append("%s: %s (%s)" % (key, exc.code, exc))
            if isinstance(exc, (AuthExpired, AuthRevoked)):
                store.notify(now, key, "access", business.location, "posts could not be read or sent: %s" % exc.code, dedupe=today.isoformat())
        finally:
            await run.client.aclose()
    return report


async def _publish_business(run: _Run, today: date, settle: timedelta, grace_days: int) -> None:
    store, key, report = run.store, run.business, run.report

    # Google moderates after it accepts: a post recorded as published can turn REJECTED later.
    state = {p.name: p.state for p in run.live}
    for row in store.rows("SELECT * FROM post WHERE business = ? AND status = 'published'", key):
        if state.get(row["remote_name"]) == "REJECTED":
            store.change("UPDATE post SET status = 'failed', note = 'Google rejected the post' WHERE id = ? AND status = 'published'", row["id"])
            run.tell("post_rejected", row, "Google rejected the post under its content policy")

    # Attempts with no recorded answer.
    for row in store.rows("SELECT * FROM post WHERE business = ? AND status = 'publishing'", key):
        if run.settled_by_profile(row, "publishing", row["attempt_token"]):
            continue
        if run.now - datetime.fromisoformat(row["attempt_at"]) >= settle:
            store.change("UPDATE post SET status = 'approved' WHERE id = ? AND status = 'publishing' AND attempt_token = ?",
                         row["id"], row["attempt_token"])
        else:
            report.unconfirmed.append(row["id"])

    for row in store.rows("SELECT * FROM post WHERE business = ? AND status = 'approved' AND day <= ? ORDER BY day, id", key, today.isoformat()):
        if run.settled_by_profile(row, "approved", row["attempt_token"]):
            continue
        if (today - date.fromisoformat(row["day"])).days > grace_days:
            if store.change("UPDATE post SET status = 'missed', note = 'its date passed before it was sent' WHERE id = ? AND status = 'approved'", row["id"]):
                report.missed.append(row["id"])
                run.tell("post_missed", row, "its date passed before it was sent")
            continue
        token = uuid.uuid4().hex
        # The claim. The text is in the condition so an edit made since this row was read is never sent unapproved.
        if not store.change("UPDATE post SET status = 'publishing', attempt_at = ?, attempt_token = ? WHERE id = ? AND status = 'approved' AND text = ?",
                            run.now.isoformat(), token, row["id"], row["text"]):
            continue
        release = ("UPDATE post SET status = 'approved', note = ? WHERE id = ? AND status = 'publishing' AND attempt_token = ?")
        try:
            remote = await run.client.create(row["text"])
        except OutcomeUnknown as exc:
            store.change("UPDATE post SET note = ? WHERE id = ? AND attempt_token = ?", "no answer: %s" % exc, row["id"], token)
            report.unconfirmed.append(row["id"])
        except (RateLimited, AuthExpired, AuthRevoked) as exc:
            store.change(release, "not sent: %s" % exc.code, row["id"], token)
            raise
        except UpstreamBroken as exc:
            store.change("UPDATE post SET status = 'failed', note = ? WHERE id = ? AND status = 'publishing' AND attempt_token = ?",
                         str(exc), row["id"], token)
            report.held.append(row["id"])
            run.tell("post_failed", row, str(exc))
        else:
            run.record(row, remote, "publishing", token, report.published)
            run.live.append(remote)
