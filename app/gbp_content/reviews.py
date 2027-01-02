"""Reviews: read them (through `app/support/google_reviews.py`), sort each into reply, queue or escalate, and send what may be sent.

    escalated   1 or 2 stars, or any legal, safety, discrimination, privacy or complaint word at any rating. A record is made for a person. Nothing is sent.
    queued      3 stars; a 4 or 5 star comment with a question, a reservation, no plainly positive word, or more than 600 characters; and every
                positive one where no automatic send is allowed. A draft waits for a person.
    sent        a 4 or 5 star review written in the last 14 days, with no text or with a positive word and none of the above, when a named person at the
                business has agreed to automatic replies and the draft is the fixed template's.

The word lists are English and cannot read sarcasm, so the automatic path asks for positive evidence instead of only the absence of bad words: a
comment in another language is queued. A review that was once escalated is never replied to automatically, even if its author later rewrites it.

STORED CONTENT. Google's API policy lets a project keep its content "temporarily for no more than 30 calendar days", so the reviewer's name is
never stored and `purge` removes the comment and the draft after 29; the review's name, rating, state and a hash of its words stay.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable

from app.connectors.base import ConnectorError
from app.support.google_reviews import GoogleReviewsClient, Review
from app.words import APOSTROPHES

from .drafting import Business, Drafter
from .guard import reply_problems
from .store import Store

RETENTION = timedelta(days=29)
MAX_AUTO_COMMENT = 600
#: An older review waits for a person, so a first run on an existing profile does not answer years of reviews at once.
MAX_AUTO_AGE = timedelta(days=14)
MAX_SEND_FAILURES = 3
#: A fall of this many stars in the average, over at least this many earlier reviews, raises a notification.
RATING_DROP = 0.2
MIN_RATED = 3

ESCALATE = {
    "legal": r"lawyers?|attorneys?|solicitors?|sue|sued|suing|lawsuit|court|legal|police|fraud\w*|scam\w*|trading standards|ombudsman|chargeback|mislead\w*|dishonest\w*|liars?|lied|cheat\w*",
    "safety": (r"injur\w*|hurt|hospital|ambulance|doctor|poison\w*|sick|ill|vomit\w*|allerg\w*|anaphyla\w*|unsafe|danger\w*|hazard\w*|fire|burn\w*|"
               r"bleed\w*|broke (?:my|his|her) \w+|stitches|glass in|rats?|mice|mouse droppings|cockroach\w*|mou?ld\w*|gas leak|electric shock|died|death|kill\w*|unhygienic|unsanitary|hygiene"),
    "discrimination or abuse": r"racis\w*|sexis\w*|homophob\w*|discriminat\w*|harass\w*|abus\w*|assault\w*|threat\w*|violen\w*|slur|grop\w*|inappropriate\w*",
    "privacy": r"privacy|my (?:data|details|personal information)|gdpr|data protection",
    "complaint": (r"complain\w*|refund\w*|money back|over ?charg\w*|charged (?:me )?twice|rip ?-?off|stole\w*|steal\w*|theft|never again|unacceptable|disgust\w*|"
                  r"appalling|awful|terrible|horrible|worst|rude\w*|disappoint\w*|damag\w*|ruined|not happy|unhappy|avoid|still waiting"),
}
HEDGE = (r"but|however|although|though|unfortunately|except|only (?:issue|problem|downside|gripe)|wish|could|should|would have|slow|wait\w*|expensive|pricey|"
         r"not|no|never|nothing|problem|issue|cold|late|dirty|closed|wrong|missing|shame|sadly|meh|okay|ok|average|fine")
POSITIVE = (r"great|good|lovely|friendly|excellent|amazing|brilliant|fantastic|love\w*|recommend\w*|helpful|best|happy|perfect\w*|nice|thank\w*|"
            r"wonderful|superb|delicious|clean|quick|pleased|enjoy\w*|awesome|beautiful|kind|professional")


def _matches(pattern: str, text: str) -> bool:
    return re.search(r"\b(?:%s)\b" % pattern, text) is not None


def triage(stars: int, comment: str) -> tuple[str, tuple[str, ...]]:
    """('escalated' | 'neutral' | 'positive', the reasons). Reasons name a category, never the review's words."""
    text = comment.translate(APOSTROPHES).casefold()
    escalate = ["%s wording" % label for label, pattern in ESCALATE.items() if _matches(pattern, text)]
    if stars <= 2:
        escalate.insert(0, "%d star review" % stars)
    if escalate:
        return "escalated", tuple(escalate)
    queue = []
    if stars == 3:
        queue.append("3 star review")
    if text.strip():
        if "?" in text:
            queue.append("asks a question")
        if len(text) > MAX_AUTO_COMMENT:
            queue.append("long comment")
        if _matches(HEDGE, text) or "n't" in text:
            queue.append("has a reservation or a negative word")
        if not _matches(POSITIVE, text):
            queue.append("no plainly positive word")
    return ("neutral", tuple(queue)) if queue else ("positive", ("%d stars" % stars,))


def version(stars: int, comment: str) -> str:
    """Changes when the author rewrites the review. Not `updateTime`: whether a reply moves it is not on the pages."""
    return hashlib.sha256(("%d\n%s" % (stars, comment)).encode("utf-8")).hexdigest()[:32]


def purge(store: Store, now: datetime) -> int:
    cutoff = (now - RETENTION).astimezone(timezone.utc).isoformat()
    return store.db.execute("UPDATE review SET comment = NULL, draft = NULL WHERE stored_at <= ? AND (comment IS NOT NULL OR draft IS NOT NULL)",
                            (cutoff,)).rowcount


@dataclass
class ReviewReport:
    sent: list[str] = field(default_factory=list)
    queued: list[str] = field(default_factory=list)
    escalated: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


async def sync_reviews(store: Store, client_for: Callable[[Business], GoogleReviewsClient], drafter: Drafter, *, now: datetime) -> ReviewReport:
    """Read every business's reviews and act on the new and changed ones. Safe to run again."""
    now = now.astimezone(timezone.utc)
    report = ReviewReport()
    purge(store, now)
    for business in store.businesses():
        client = client_for(business)
        try:
            before, rated = _rating(store, business.key)
            for review in await client.reviews():
                await _handle(store, client, drafter, business, review, now, report)
            after, _ = _rating(store, business.key)
            if rated >= MIN_RATED and before - after >= RATING_DROP:  # a first run has nothing to compare with
                store.notify(now, business.key, "rating_drop", business.location, "average rating fell from %.1f to %.1f" % (before, after),
                             dedupe=now.date().isoformat())
        except ConnectorError as exc:
            report.errors.append("%s: %s (%s)" % (business.key, exc.code, exc))
            store.notify(now, business.key, "access", business.location, "reviews could not be read: %s" % exc.code, dedupe=now.date().isoformat())
        finally:
            await client.aclose()
    return report


def _rating(store: Store, business_key: str) -> tuple[float, int]:
    """(average stars, how many) over the reviews seen so far; stars stay after the comment is purged."""
    row = store.one("SELECT avg(stars) AS a, count(*) AS n FROM review WHERE business = ?", business_key)
    return (row["a"] or 0.0), row["n"]


async def _handle(store: Store, client: GoogleReviewsClient, drafter: Drafter, business: Business, review: Review,
                  now: datetime, report: ReviewReport) -> None:
    name, seen = review.name, version(review.stars, review.comment)
    row = store.one("SELECT * FROM review WHERE name = ?", name)
    if row is None:
        if review.answered:  # somebody has replied: keep no content, only enough to notice a rewrite
            store.db.execute("INSERT OR IGNORE INTO review (name, business, version, stars, status, replied_by, stored_at) "
                             "VALUES (?, ?, ?, ?, 'closed', 'someone else', ?)", (name, business.key, seen, review.stars, now.isoformat()))
            return
        store.db.execute("INSERT OR IGNORE INTO review (name, business, version, stars, comment, status, stored_at) VALUES (?, ?, ?, ?, ?, 'new', ?)",
                         (name, business.key, seen, review.stars, review.comment, now.isoformat()))
    elif row["version"] != seen:
        store.db.execute("UPDATE review SET version = ?, stars = ?, comment = ?, status = 'new', draft = NULL, failures = 0, stored_at = ? WHERE name = ?",
                         (seen, review.stars, review.comment, now.isoformat(), name))
    elif row["status"] == "replied":
        if review.reply_state == "REJECTED":  # never sent again by itself: the same words would be rejected again
            _escalate(store, business, review, seen, ("Google rejected the reply",), row["draft"], now, report)
        return
    elif row["status"] in ("queued", "escalated", "replying") and review.answered:
        done, who = ("replied", "found on the profile") if row["status"] == "replying" else ("closed", "someone else")
        store.db.execute("UPDATE review SET status = ?, replied_by = ? WHERE name = ?", (done, who, name))
        store.log(now, business.key, name, "found a reply on the profile", "sync")
        return
    elif row["status"] == "closed" and not review.answered:  # the reply that was there is gone or was rejected: look at it again
        store.db.execute("UPDATE review SET status = 'new', comment = ?, stored_at = ? WHERE name = ?", (review.comment, now.isoformat(), name))
    elif row["status"] not in ("new", "replying"):
        return

    row = store.one("SELECT * FROM review WHERE name = ?", name)
    kind, reasons = triage(review.stars, review.comment)
    if kind == "escalated":
        _escalate(store, business, review, seen, reasons, drafter.reply(business, review, "escalated").text, now, report)
        return

    draft = drafter.reply(business, review, kind)
    held: tuple[str, ...] = ()
    if row["ever_escalated"]:
        held = ("was escalated before",)
    elif review.answered or row["replied_by"]:
        held = ("there was already a reply",)
    elif kind == "neutral":
        held = reasons
    elif now - review.created_at > MAX_AUTO_AGE:
        held = ("written more than %d days ago" % MAX_AUTO_AGE.days,)
    elif review.reply_state == "REJECTED":
        held = ("an earlier reply was rejected",)
    elif not business.auto_reply_consent_by.strip():
        held = ("no consent to automatic replies on record",)
    elif not draft.auto_safe:
        held = ("the draft was not written by the fixed template",)
    elif reply_problems(draft.text):
        held = tuple(reply_problems(draft.text))
    if held:
        _queue(store, name, held, draft.text)
        report.queued.append(name)
        return

    store.db.execute("UPDATE review SET status = 'replying', draft = ?, reasons = ? WHERE name = ?", (draft.text, json.dumps(reasons), name))
    try:
        await client.reply(name, draft.text)
    except ConnectorError as exc:
        report.errors.append("%s: %s" % (name, exc.code))
        store.db.execute("UPDATE review SET failures = failures + 1 WHERE name = ?", (name,))
        if row["failures"] + 1 >= MAX_SEND_FAILURES:
            _queue(store, name, ("sending failed %d times" % MAX_SEND_FAILURES,), draft.text)
            store.notify(now, business.key, "reply_failed", name, "sending a reply failed %d times" % MAX_SEND_FAILURES, dedupe=seen)
        return
    actor = "automatic, agreed by " + business.auto_reply_consent_by
    store.db.execute("UPDATE review SET status = 'replied', replied_by = ? WHERE name = ?", (actor, name))
    store.log(now, business.key, name, "reply sent", actor)
    report.sent.append(name)


def _queue(store: Store, name: str, reasons: tuple[str, ...], draft: str) -> None:
    store.db.execute("UPDATE review SET status = 'queued', reasons = ?, draft = ? WHERE name = ?", (json.dumps(reasons), draft, name))


def _escalate(store: Store, business: Business, review: Review, seen: str, reasons: tuple[str, ...], draft: str | None,
              now: datetime, report: ReviewReport) -> None:
    # The record first: a run that dies between the two lines repeats both, and the record is kept once.
    store.notify(now, business.key, "escalation", review.name, ", ".join(reasons), dedupe="%s %s" % (seen, reasons[0]))
    store.db.execute("UPDATE review SET status = 'escalated', ever_escalated = 1, reasons = ?, draft = ? WHERE name = ?",
                     (json.dumps(reasons), draft, review.name))
    report.escalated.append(review.name)


async def approve_reply(store: Store, client: GoogleReviewsClient, name: str, by: str, *, now: datetime, text: str | None = None) -> None:
    """Send a queued or escalated review's reply on a person's say. Refused if the review changed since it was read."""
    now = now.astimezone(timezone.utc)
    if not by or not by.strip():
        raise ValueError("name the person approving the reply")
    row = store.one("SELECT * FROM review WHERE name = ?", name)
    if row is None or row["status"] not in ("queued", "escalated"):
        raise ValueError("%r is not waiting for a reply" % name)
    words = text if text is not None else row["draft"]
    problems = reply_problems(words or "")
    if problems:
        raise ValueError("; ".join(problems))
    current = next((r for r in await client.reviews() if r.name == name), None)
    if current is None or version(current.stars, current.comment) != row["version"]:
        raise ValueError("the review changed or was removed since it was read: run the sync and look again")
    if current.answered and not row["replied_by"]:
        raise ValueError("somebody has replied to this review since it was queued")
    await client.reply(name, words)
    store.db.execute("UPDATE review SET status = 'replied', draft = ?, replied_by = ? WHERE name = ?", (words, by.strip(), name))
    store.log(now, row["business"], name, "reply sent", by.strip())
