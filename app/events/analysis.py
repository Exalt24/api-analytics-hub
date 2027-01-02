# LIFESPAN: permanent (the event analysis: people, touches, attribution credit, funnel, churn and revenue per person, all pure)
"""What the stored events say, as pure functions over a list of events. No database and no clock: the caller passes the rows and "now".

PEOPLE. An event carries an anonymous id (the browser) and sometimes a user id (identify() was called). `resolve_people` joins them: every anonymous id that was ever seen next to a user id
becomes that user, so a visitor's earlier anonymous events and their later signed in ones are one person. If one anonymous id was seen with two different users (a shared computer) it
belongs to the user it was seen with FIRST (earliest by time, then by id, so the answer never depends on the order the rows arrive in). An event that names its own user stays with that user; only the unlabelled events of that browser go to the first one.

TOUCHES. A touch is the start of a run of events that carry the same campaign values: it begins when the source, medium, campaign, click id or channel differs from the person's previous
event, or after 30 minutes without an event. Attribution works on touches, not on events, so ten page views of one ad visit are one touch.

ATTRIBUTION. A conversion (a purchase with a value) is credited to the touches inside a 30 day window before it. `direct` touches are set aside whenever any other touch is in the window
(a person who came from an ad and later typed the address still came from the ad). Three models: first touch (all of it to the earliest touch), last touch (all of it to the latest) and
linear (split equally). Money is split in integer minor units by the largest remainder, the earliest touches taking the remainder, so the credits ALWAYS add up to the conversion exactly:
a report that is a cent off is a report nobody trusts. A conversion with no touch in the window is credited to `unattributed`.

FUNNEL, CHURN AND REVENUE PER PERSON are below. The limits are written in docs/events.md.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Iterable, Mapping, Sequence

SESSION_GAP = timedelta(minutes=30)
WINDOW_DAYS = 30
MODELS = ("first_touch", "last_touch", "linear")
UNATTRIBUTED = "unattributed"


@dataclass(frozen=True)
class Row:
    """The columns of tracked_event the analysis reads."""
    event_id: str
    name: str
    anonymous_id: str
    user_id: str | None
    occurred_at: datetime
    channel: str
    source: str | None = None
    medium: str | None = None
    campaign: str | None = None
    click_id: str | None = None
    value_minor: int | None = None
    currency: str | None = None


@dataclass(frozen=True)
class Touch:
    at: datetime
    channel: str
    campaign: str | None


def resolve_people(rows: Iterable[Row]) -> dict[str, str]:
    """anonymous id -> person key. A person key is a user id when the anonymous id was ever seen with one, else the anonymous id itself."""
    first_seen: dict[str, tuple[datetime, str]] = {}
    for row in rows:
        if row.user_id:
            seen = (row.occurred_at, row.user_id)
            if row.anonymous_id not in first_seen or seen < first_seen[row.anonymous_id]:
                first_seen[row.anonymous_id] = seen
    return {anon: "user:" + user for anon, (_, user) in first_seen.items()}


def group_by_person(rows: Iterable[Row]) -> dict[str, list[Row]]:
    rows = list(rows)
    mapping = resolve_people(rows)
    people: dict[str, list[Row]] = defaultdict(list)
    for row in rows:
        # an event that names its own user keeps that user; an unlabelled one goes to whoever its browser was first seen with, else it stays anonymous
        people["user:" + row.user_id if row.user_id else mapping.get(row.anonymous_id) or "anon:" + row.anonymous_id].append(row)
    for events in people.values():
        events.sort(key=lambda r: (r.occurred_at, r.event_id))
    return dict(people)


def touches(events: Sequence[Row]) -> list[Touch]:
    """The touches of one person's events, which must already be in time order."""
    found: list[Touch] = []
    previous: Row | None = None
    for row in events:
        same = (previous is not None and (row.channel, row.source, row.medium, row.campaign, row.click_id) == (previous.channel, previous.source, previous.medium, previous.campaign, previous.click_id)
                and row.occurred_at - previous.occurred_at < SESSION_GAP)
        if not same:
            found.append(Touch(row.occurred_at, row.channel, row.campaign))
        previous = row
    return found


def split_minor(total: int, weights: Sequence[int]) -> list[int]:
    """`total` split in proportion to whole number weights, the pieces adding up to `total` exactly (largest remainder; the earlier index takes a tie)."""
    if total < 0 or not weights or any(w < 0 for w in weights) or sum(weights) == 0:
        raise ValueError("cannot split %r by %r" % (total, list(weights)))
    whole = sum(weights)
    base = [total * w // whole for w in weights]
    left = total - sum(base)
    order = sorted(range(len(weights)), key=lambda i: (-(total * weights[i] % whole), i))
    for i in order[:left]:
        base[i] += 1
    return base


def credit(found: Sequence[Touch], conversion_at: datetime, value_minor: int, model: str, window_days: int = WINDOW_DAYS) -> dict[str, int]:
    """Channel -> minor units for ONE conversion. The values add up to `value_minor`."""
    if model not in MODELS:
        raise ValueError("model must be one of %s" % ", ".join(MODELS))
    inside = [t for t in found if t.at <= conversion_at and conversion_at - t.at <= timedelta(days=window_days)]
    inside.sort(key=lambda t: t.at)
    if any(t.channel != "direct" for t in inside):
        inside = [t for t in inside if t.channel != "direct"]
    if not inside:
        return {UNATTRIBUTED: value_minor}
    if model == "first_touch":
        return {inside[0].channel: value_minor}
    if model == "last_touch":
        return {inside[-1].channel: value_minor}
    out: dict[str, int] = defaultdict(int)
    for t, part in zip(inside, split_minor(value_minor, [1] * len(inside))):
        out[t.channel] += part
    return dict(out)


def attribute(rows: Iterable[Row], model: str, *, conversion_name: str = "purchase", window_days: int = WINDOW_DAYS) -> list[dict]:
    """Credit per (channel, currency) over every person's conversions, largest first."""
    totals: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])
    for events in group_by_person(rows).values():
        found = touches(events)
        for row in events:
            if row.name != conversion_name or row.value_minor is None or row.currency is None:
                continue
            shares = credit(found, row.occurred_at, row.value_minor, model, window_days)
            for channel, part in shares.items():
                totals[(channel, row.currency)][0] += part
            # a conversion is counted once, for the channel with the largest share (ties to the name that sorts first), so the counts add up to the number of purchases
            best = min(shares.items(), key=lambda kv: (-kv[1], kv[0]))[0]
            totals[(best, row.currency)][1] += 1
    return sorted(({"channel": c, "currency": cur, "credit_minor": v[0], "conversions": v[1]} for (c, cur), v in totals.items()),
                  key=lambda r: (-r["credit_minor"], r["channel"], r["currency"]))


def funnel(rows: Iterable[Row], steps: Sequence[str], *, window_days: int = 7) -> list[dict]:
    """How many people reached each step in order, each later step within `window_days` of a first step. A person counts for the furthest they got in any one
    window, so one who left and came back to buy has converted."""
    if len(steps) < 2:
        raise ValueError("a funnel needs at least two steps")
    window = timedelta(days=window_days)
    reached = [0] * len(steps)
    for events in group_by_person(rows).values():
        # for each number of steps done so far, the latest first step that got there: a later start leaves the most time for the rest
        began: list = [None] * len(steps)
        for row in events:
            # the deepest first, so that one event is never two steps
            for done in range(len(steps) - 1, 0, -1):
                start = began[done - 1]
                if row.name == steps[done] and start is not None and row.occurred_at - start <= window and (began[done] is None or start > began[done]):
                    began[done] = start
            if row.name == steps[0]:
                began[0] = row.occurred_at
        depth = max((done + 1 for done, start in enumerate(began) if start is not None), default=0)
        for i in range(depth):
            reached[i] += 1
    out = []
    for i, step in enumerate(steps):
        out.append({"step": step, "people": reached[i], "of_previous": None if i == 0 else (reached[i] * 10000 // reached[i - 1] if reached[i - 1] else 0),
                    "of_first": reached[i] * 10000 // reached[0] if reached[0] else 0})
    return out


def first_touch_channel(events: Sequence[Row]) -> str:
    found = touches(events)
    non_direct = [t for t in found if t.channel != "direct"]
    return (non_direct or found)[0].channel if found else "direct"


def churn(rows: Iterable[Row], as_of: datetime, *, inactive_days: int = 30, min_active_days: int = 2) -> list[dict]:
    """By the channel a person first came from: people who were active on at least `min_active_days` different days, and how many of them have been silent for `inactive_days` or more as of `as_of`.
    Rates are in basis points (10000 is all of them). A person seen on one day only is not counted: one visit is not a customer who left."""
    counts: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for events in group_by_person(rows).values():
        events = [e for e in events if e.occurred_at <= as_of]
        if len({e.occurred_at.date() for e in events}) < min_active_days:
            continue
        channel = first_touch_channel(events)
        counts[channel][0] += 1
        if as_of - events[-1].occurred_at >= timedelta(days=inactive_days):
            counts[channel][1] += 1
    return sorted(({"channel": c, "people": v[0], "churned": v[1], "churn_bp": v[1] * 10000 // v[0]} for c, v in counts.items()), key=lambda r: (-r["people"], r["channel"]))


def revenue_per_person(rows: Iterable[Row], *, conversion_name: str = "purchase") -> list[dict]:
    """By first touch channel and currency: people who arrived through it, the revenue they brought and the revenue per person (whole minor units, halves rounded up)."""
    people: dict[str, int] = defaultdict(int)
    revenue: dict[tuple[str, str], int] = defaultdict(int)
    for events in group_by_person(rows).values():
        channel = first_touch_channel(events)
        people[channel] += 1
        for row in events:
            if row.name == conversion_name and row.value_minor is not None and row.currency is not None:
                revenue[(channel, row.currency)] += row.value_minor
    return sorted(({"channel": c, "currency": cur, "people": people[c], "revenue_minor": v, "per_person_minor": (2 * v + people[c]) // (2 * people[c])} for (c, cur), v in revenue.items()),
                  key=lambda r: (-r["revenue_minor"], r["channel"], r["currency"]))


def rows_from_records(records: Iterable[Mapping]) -> list[Row]:
    """Rows from database records (asyncpg) with the same column names as tracked_event."""
    return [Row(r["event_id"], r["name"], r["anonymous_id"], r["user_id"], r["occurred_at"], r["channel"], r["source"], r["medium"], r["campaign"], r["click_id"], r["value_minor"], r["currency"]) for r in records]
