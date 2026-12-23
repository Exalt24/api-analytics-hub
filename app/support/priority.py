"""One support queue, most urgent first, from Help Scout tags, waiting time and customer history, plus unanswered low Google reviews.

The score is a plain sum, and every part of it is named in the item's `reasons`, so a person can see why a ticket is where it is.

    conversation (active or pending)
        tags       the weight of each distinct tag on it (the caller's table, matched without regard to case)
        waiting    1 point for each whole hour the customer has been waiting, up to 72
        history    5 points for each OTHER conversation the same customer opened in the last 90 days, up to 25
    review (1 to 3 stars with no reply, or with a rejected one)
        stars      1 star 60, 2 stars 45, 3 stars 25
        age        1 point for each whole hour since it was written, up to 72

Equal scores go to whichever has waited longer. A review is not matched to a Help Scout customer: a review carries only a display name, and two
people can share one.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Iterable, Mapping

from .google_reviews import Review
from .helpscout import Conversation

OPEN_STATUSES = frozenset({"active", "pending"})
HOUR_CAP = 72
HISTORY_DAYS = 90
HISTORY_POINTS, HISTORY_CAP = 5, 25
REVIEW_POINTS = {1: 60, 2: 45, 3: 25}


@dataclass(frozen=True)
class Item:
    kind: str  # "conversation" or "review"
    ref: str
    title: str
    score: int
    reasons: tuple[str, ...]
    since: datetime


def _hours(since: datetime, now: datetime) -> int:
    return min(HOUR_CAP, max(0, int((now - since).total_seconds() // 3600)))


def rank(conversations: Iterable[Conversation], history: Iterable[Conversation], reviews: Iterable[Review],
         *, tag_weights: Mapping[str, int], now: datetime) -> list[Item]:
    weights = {tag.casefold(): weight for tag, weight in tag_weights.items()}
    earliest = now - timedelta(days=HISTORY_DAYS)
    opened: dict[int, set[int]] = {}
    for past in history:
        if past.customer_id is not None and past.status != "spam" and past.created_at >= earliest:
            opened.setdefault(past.customer_id, set()).add(past.id)

    items: list[Item] = []
    for c in conversations:
        if c.status not in OPEN_STATUSES:
            continue
        score, reasons = 0, []
        for tag in sorted({t.casefold() for t in c.tags}):
            if weights.get(tag):
                score += weights[tag]
                reasons.append("tag %s %+d" % (tag, weights[tag]))
        since = c.waiting_since or c.created_at
        if c.waiting_since is not None and _hours(c.waiting_since, now):
            score += _hours(c.waiting_since, now)
            reasons.append("waiting %+d" % _hours(c.waiting_since, now))
        others = len(opened.get(c.customer_id, set()) - {c.id}) if c.customer_id is not None else 0
        if others:
            points = min(HISTORY_CAP, others * HISTORY_POINTS)
            score += points
            reasons.append("%d other in %d days %+d" % (others, HISTORY_DAYS, points))
        items.append(Item("conversation", str(c.number), c.subject, score, tuple(reasons), since))

    for r in reviews:
        if r.answered or r.stars not in REVIEW_POINTS:
            continue
        age = _hours(r.created_at, now)
        reasons = ["%d star review with no reply %+d" % (r.stars, REVIEW_POINTS[r.stars])]
        if age:
            reasons.append("age %+d" % age)
        items.append(Item("review", r.name, r.comment or "(rating only)", REVIEW_POINTS[r.stars] + age, tuple(reasons), r.created_at))

    return sorted(items, key=lambda i: (-i.score, i.since, i.kind, i.ref))


def unknown_tags(tag_weights: Mapping[str, int], existing: Iterable[str]) -> list[str]:
    """Weighted tags the account does not have, which is how a typo in the table shows."""
    have = {name.casefold() for name in existing}
    return sorted(tag for tag in tag_weights if tag.casefold() not in have)


async def build_queue(helpscout, reviews_client, *, tag_weights: Mapping[str, int], now: datetime) -> list[Item]:
    """Read Help Scout and (when a reviews client is given) Google, then rank."""
    open_now = await helpscout.conversations(status="open")
    history = await helpscout.conversations(status="all", created_since=now - timedelta(days=HISTORY_DAYS))
    reviews = await reviews_client.reviews() if reviews_client is not None else []
    return rank(open_now, history, reviews, tag_weights=tag_weights, now=now)
