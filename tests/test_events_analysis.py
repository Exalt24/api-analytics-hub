# LIFESPAN: permanent (the event analysis rules: people, touches, attribution credit, funnel, churn and revenue per person)
"""The analysis over stored events, with no database. Hand worked cases first, then properties over seeded random worlds.

The properties that matter most: credit always adds up to the conversion to the last minor unit under every model, the order the rows arrive in never changes an answer, and first touch and
last touch agree with a plain oracle written without the module's touch grouping.
"""
from __future__ import annotations

import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.events import analysis as an  # noqa: E402
from app.events.analysis import Row, Touch  # noqa: E402

T0 = datetime(2026, 11, 1, 9, 0, tzinfo=timezone.utc)
_ids = iter(range(10**9))


def row(minutes=0, anon="anon-1", name="page_view", user=None, channel="direct", source=None, medium=None, campaign=None, click=None, value=None, currency=None, days=0):
    return Row("ev%09d" % next(_ids), name, anon, user, T0 + timedelta(days=days, minutes=minutes), channel, source, medium, campaign, click, value, currency)


# ---- people

def test_an_anonymous_id_seen_with_a_user_makes_the_earlier_and_later_events_one_person():
    rows = [row(0, "browser-a"), row(5, "browser-a", "signup", user="u1"), row(9, "browser-a", "purchase", user="u1"), row(1, "browser-b", user="u1"), row(2, "browser-c")]
    people = an.group_by_person(rows)
    assert sorted(people) == ["anon:browser-c", "user:u1"]
    assert len(people["user:u1"]) == 4
    assert [r.occurred_at for r in people["user:u1"]] == sorted(r.occurred_at for r in people["user:u1"])


def test_a_shared_browser_belongs_to_the_user_seen_with_it_first_whatever_the_row_order():
    rows = [row(0, "kiosk", user="first"), row(30, "kiosk", user="second"), row(60, "kiosk")]
    for seed in range(10):
        shuffled = rows[:]
        random.Random(seed).shuffle(shuffled)
        assert an.resolve_people(shuffled) == {"kiosk": "user:first"}
        people = an.group_by_person(shuffled)
        assert {k: len(v) for k, v in people.items()} == {"user:first": 2, "user:second": 1}


# ---- touches

def test_events_of_one_campaign_visit_are_one_touch_and_a_gap_or_a_new_campaign_starts_another():
    events = [row(0, channel="paid_search", campaign="a"), row(5, channel="paid_search", campaign="a"), row(20, channel="paid_search", campaign="a"),
              row(60, channel="paid_search", campaign="a"),                                          # 40 minutes of silence: a new visit
              row(61, channel="email", campaign="b")]                                              # new campaign: a new touch
    found = an.touches(events)
    assert [(t.channel, t.campaign) for t in found] == [("paid_search", "a"), ("paid_search", "a"), ("email", "b")]
    assert found[1].at == T0 + timedelta(minutes=60)


def test_the_session_gap_is_thirty_minutes_exactly():
    assert len(an.touches([row(0), row(29, name="x"), row(58)])) == 1
    assert len(an.touches([row(0), row(30)])) == 2


# ---- splitting money

@pytest.mark.parametrize("total,weights,expected", [(100, [1, 1, 1], [34, 33, 33]), (10, [1, 1, 1], [4, 3, 3]), (0, [1, 1], [0, 0]), (5, [1], [5]), (99, [1, 2], [33, 66]), (7, [3, 1], [5, 2])])
def test_split_minor_worked(total, weights, expected):
    assert an.split_minor(total, weights) == expected


def test_split_minor_always_adds_up_and_equal_weights_differ_by_at_most_one():
    rng = random.Random(7)
    for _ in range(500):
        total, n = rng.randint(0, 10**7), rng.randint(1, 9)
        weights = [rng.randint(0, 5) for _ in range(n)]
        if sum(weights) == 0:
            weights[0] = 1
        parts = an.split_minor(total, weights)
        assert sum(parts) == total and all(p >= 0 for p in parts)
        equal = an.split_minor(total, [1] * n)
        assert sum(equal) == total and max(equal) - min(equal) <= 1


@pytest.mark.parametrize("total,weights", [(-1, [1]), (5, []), (5, [0, 0]), (5, [1, -1])])
def test_split_minor_refuses_what_cannot_be_split(total, weights):
    with pytest.raises(ValueError):
        an.split_minor(total, weights)


# ---- credit for one conversion

def tp(days, channel, campaign=None):
    return Touch(T0 + timedelta(days=days), channel, campaign)


CONV = T0 + timedelta(days=20)


def test_the_three_models_on_one_journey():
    found = [tp(1, "paid_social"), tp(8, "organic_search"), tp(15, "email"), tp(19, "direct")]
    assert an.credit(found, CONV, 9000, "first_touch") == {"paid_social": 9000}
    assert an.credit(found, CONV, 9000, "last_touch") == {"email": 9000}
    assert an.credit(found, CONV, 9000, "linear") == {"paid_social": 3000, "organic_search": 3000, "email": 3000}


def test_direct_is_set_aside_unless_it_is_all_there_is():
    assert an.credit([tp(5, "direct"), tp(9, "paid_search")], CONV, 100, "last_touch") == {"paid_search": 100}
    assert an.credit([tp(5, "direct"), tp(9, "direct")], CONV, 100, "last_touch") == {"direct": 100}
    assert an.credit([tp(5, "direct"), tp(9, "paid_search")], CONV, 100, "first_touch") == {"paid_search": 100}


def test_the_window_is_thirty_days_inclusive_and_nothing_after_the_conversion_counts():
    edge = [Touch(CONV - timedelta(days=30), "email", None)]
    assert an.credit(edge, CONV, 100, "last_touch") == {"email": 100}
    assert an.credit([Touch(CONV - timedelta(days=30, seconds=1), "email", None)], CONV, 100, "last_touch") == {an.UNATTRIBUTED: 100}
    assert an.credit([Touch(CONV + timedelta(seconds=1), "email", None)], CONV, 100, "last_touch") == {an.UNATTRIBUTED: 100}
    assert an.credit([Touch(CONV - timedelta(days=10), "email", None)], CONV, 100, "last_touch", window_days=7) == {an.UNATTRIBUTED: 100}
    assert an.credit([], CONV, 100, "linear") == {an.UNATTRIBUTED: 100}


def test_linear_with_a_remainder_gives_it_to_the_earliest_touch_and_adds_up():
    credit = an.credit([tp(1, "email"), tp(2, "paid_search"), tp(3, "organic_social")], CONV, 100, "linear")
    assert credit == {"email": 34, "paid_search": 33, "organic_social": 33} and sum(credit.values()) == 100


def test_two_touches_of_one_channel_are_added_together_in_linear():
    assert an.credit([tp(1, "email"), tp(2, "email"), tp(3, "paid_search")], CONV, 90, "linear") == {"email": 60, "paid_search": 30}


def test_an_unknown_model_is_refused():
    with pytest.raises(ValueError, match="model"):
        an.credit([tp(1, "email")], CONV, 100, "position_based")


# ---- attribution over a whole set of events

def journey(anon, user=None, visits=(), buy_at=None, value=None, currency="USD"):
    rows = []
    for minute, channel, campaign in visits:
        rows.append(row(minute, anon, user=user, channel=channel, campaign=campaign))
    if buy_at is not None:
        rows.append(row(buy_at, anon, "purchase", user=user, channel=visits[-1][1] if visits else "direct", campaign=visits[-1][2] if visits else None, value=value, currency=currency))
    return rows


def test_attribute_worked_example_with_two_people_and_two_currencies():
    day = 24 * 60
    rows = (journey("a", "u1", [(0, "paid_search", "s"), (3 * day, "email", "e")], 3 * day + 10, 6000)
            + journey("b", None, [(0, "organic_search", None)], 60, 2500, "PHP")
            + journey("c", None, [(0, "direct", None)], 30, 700))
    assert an.attribute(rows, "last_touch") == [
        {"channel": "email", "currency": "USD", "credit_minor": 6000, "conversions": 1},
        {"channel": "organic_search", "currency": "PHP", "credit_minor": 2500, "conversions": 1},
        {"channel": "direct", "currency": "USD", "credit_minor": 700, "conversions": 1}]
    assert an.attribute(rows, "first_touch")[0] == {"channel": "paid_search", "currency": "USD", "credit_minor": 6000, "conversions": 1}
    linear = {(r["channel"], r["currency"]): r["credit_minor"] for r in an.attribute(rows, "linear")}
    assert linear[("paid_search", "USD")] == 3000 and linear[("email", "USD")] == 3000


def test_a_split_conversion_is_counted_once_for_the_channel_with_the_largest_share_and_a_tie_goes_to_the_name_that_sorts_first():
    day = 24 * 60
    tied = journey("a", None, [(0, "paid_search", "s"), (3 * day, "email", "e")], 3 * day + 10, 6000)
    assert sorted((r["channel"], r["conversions"]) for r in an.attribute(tied, "linear")) == [("email", 1), ("paid_search", 0)]
    email_heavy = journey("b", None, [(0, "email", "e1"), (day, "email", "e2"), (2 * day, "paid_search", "s")], 2 * day + 10, 9000)
    by_channel = {r["channel"]: r for r in an.attribute(email_heavy, "linear")}
    assert (by_channel["email"]["credit_minor"], by_channel["email"]["conversions"]) == (6000, 1)
    assert (by_channel["paid_search"]["credit_minor"], by_channel["paid_search"]["conversions"]) == (3000, 0)


def test_a_purchase_without_a_value_or_with_another_name_is_not_a_conversion():
    rows = [row(0, channel="email"), row(5, name="purchase", channel="email"), row(6, name="refund", channel="email", value=100, currency="USD")]
    assert an.attribute(rows, "last_touch") == []
    assert an.attribute([row(0, channel="email"), row(5, name="order", channel="email", value=100, currency="USD")], "last_touch", conversion_name="order")[0]["credit_minor"] == 100


def world(seed):
    rng = random.Random(seed)
    rows = []
    channels = ["paid_search", "paid_social", "email", "organic_search", "referral", "direct"]
    for p in range(rng.randint(1, 8)):
        anon, user = "browser-%d-%d" % (seed, p), ("user-%d-%d" % (seed, p) if rng.random() < 0.5 else None)
        for _ in range(rng.randint(1, 9)):
            minute = rng.randint(0, 45 * 24 * 60)
            channel = rng.choice(channels)
            rows.append(row(minute, anon, user=user if rng.random() < 0.6 else None, channel=channel, campaign=rng.choice(["a", "b", None])))
            if rng.random() < 0.35:
                rows.append(row(minute + rng.randint(0, 3000), anon, "purchase", user=user, channel=channel, value=rng.randint(0, 99999), currency=rng.choice(["USD", "PHP"])))
    return rows


@pytest.mark.parametrize("model", an.MODELS)
def test_credit_adds_up_to_the_purchases_for_every_model_over_300_worlds(model):
    for seed in range(300):
        rows = world(seed)
        bought = {}
        for r in rows:
            if r.name == "purchase":
                bought[r.currency] = bought.get(r.currency, 0) + r.value_minor
        credited, counted = {}, 0
        for line in an.attribute(rows, model):
            credited[line["currency"]] = credited.get(line["currency"], 0) + line["credit_minor"]
            counted += line["conversions"]
        assert credited == {k: v for k, v in bought.items()}, (seed, model)
        assert counted == sum(1 for r in rows if r.name == "purchase"), (seed, model)


def test_the_answer_never_depends_on_the_order_rows_arrive_in():
    for seed in range(60):
        rows = world(seed)
        shuffled = rows[:]
        random.Random(seed + 1000).shuffle(shuffled)
        for model in an.MODELS:
            assert an.attribute(rows, model) == an.attribute(shuffled, model), (seed, model)
        assert an.revenue_per_person(rows) == an.revenue_per_person(shuffled)
        assert an.churn(rows, T0 + timedelta(days=80)) == an.churn(shuffled, T0 + timedelta(days=80))


def oracle(rows, model):
    """First and last touch by looking at events directly (no touch grouping): the channel of the earliest or latest non direct event in the 30 days before each purchase."""
    totals = {}
    for events in an.group_by_person(rows).values():
        for buy in (e for e in events if e.name == "purchase"):
            seen = [e for e in events if e.occurred_at <= buy.occurred_at and buy.occurred_at - e.occurred_at <= timedelta(days=30)]
            if any(e.channel != "direct" for e in seen):
                seen = [e for e in seen if e.channel != "direct"]
            channel = an.UNATTRIBUTED if not seen else (seen[0] if model == "first_touch" else seen[-1]).channel
            totals[(channel, buy.currency)] = totals.get((channel, buy.currency), 0) + buy.value_minor
    return totals


@pytest.mark.parametrize("model", ["first_touch", "last_touch"])
def test_first_and_last_touch_agree_with_a_plain_oracle_over_300_worlds(model):
    for seed in range(300):
        rows = world(seed)
        got = {(r["channel"], r["currency"]): r["credit_minor"] for r in an.attribute(rows, model)}
        assert {k: v for k, v in got.items() if v} == {k: v for k, v in oracle(rows, model).items() if v}, (seed, model)


# ---- funnel

def test_funnel_counts_people_who_reached_each_step_in_order_within_the_window():
    day = 24 * 60
    rows = [row(0, "p1", "page_view"), row(10, "p1", "signup"), row(20, "p1", "purchase"),
            row(0, "p2", "page_view"), row(10, "p2", "signup"),
            row(0, "p3", "page_view"),
            row(0, "p4", "signup"), row(5, "p4", "page_view"),                     # wrong order: only the page view counts
            row(0, "p5", "page_view"), row(8 * day, "p5", "signup")]                 # too late for a seven day window
    out = an.funnel(rows, ["page_view", "signup", "purchase"])
    assert [(s["step"], s["people"]) for s in out] == [("page_view", 5), ("signup", 2), ("purchase", 1)]
    assert [s["of_previous"] for s in out] == [None, 4000, 5000]
    assert [s["of_first"] for s in out] == [10000, 4000, 2000]
    assert an.funnel(rows, ["page_view", "signup"], window_days=9)[1]["people"] == 3


def test_a_visitor_who_signs_up_later_is_one_person_in_the_funnel():
    rows = [row(0, "browser-a", "page_view"), row(10, "browser-a", "signup", user="u9"), row(30, "browser-z", "purchase", user="u9")]
    assert [s["people"] for s in an.funnel(rows, ["page_view", "signup", "purchase"])] == [1, 1, 1]


def test_a_person_who_comes_back_after_the_window_and_buys_has_converted():
    day = 24 * 60
    back = [row(0, "p1", "page_view"), row(10 * day, "p1", "page_view"), row(10 * day + 60, "p1", "purchase")]
    assert [s["people"] for s in an.funnel(back, ["page_view", "purchase"])] == [1, 1]
    # the furthest a person got in any one window, never steps gathered from two of them
    split = [row(0, "p2", "page_view"), row(10, "p2", "signup"), row(10 * day, "p2", "page_view"), row(10 * day + 5, "p2", "purchase")]
    assert [s["people"] for s in an.funnel(split, ["page_view", "signup", "purchase"])] == [1, 1, 0]
    # one event is one step, even where two steps have the same name
    once = [row(0, "p3", "page_view")]
    assert [s["people"] for s in an.funnel(once, ["page_view", "page_view"])] == [1, 0]


def test_a_funnel_needs_two_steps_and_an_empty_one_is_all_zero():
    with pytest.raises(ValueError):
        an.funnel([], ["page_view"])
    assert [s["people"] for s in an.funnel([], ["a", "b"])] == [0, 0]


# ---- churn and revenue per person

def test_churn_counts_returning_people_who_went_quiet_by_first_channel():
    day = 24 * 60
    rows = [row(0, "a", channel="paid_search"), row(5 * day, "a", channel="direct"),                   # active on two days, then 95 days silent: churned
            row(0, "b", channel="paid_search"), row(60 * day, "b", channel="direct"),                 # came back 20 days before as_of: not churned
            row(0, "c", channel="email"),                                                             # one day only: not counted
            row(0, "d", channel="email"), row(day, "d", channel="email")]                              # two days then silent: churned
    out = an.churn(rows, T0 + timedelta(days=80), inactive_days=30)
    assert out == [{"channel": "paid_search", "people": 2, "churned": 1, "churn_bp": 5000}, {"channel": "email", "people": 1, "churned": 1, "churn_bp": 10000}]
    every_visitor = an.churn(rows, T0 + timedelta(days=80), inactive_days=30, min_active_days=1)
    assert [(r["channel"], r["people"], r["churned"]) for r in every_visitor] == [("email", 2, 2), ("paid_search", 2, 1)]


def test_churn_ignores_events_after_the_date_asked_about():
    day = 24 * 60
    rows = [row(0, "a", channel="email"), row(day, "a", channel="email"), row(70 * day, "a", channel="email")]
    assert an.churn(rows, T0 + timedelta(days=40))[0]["churned"] == 1
    assert an.churn(rows, T0 + timedelta(days=75))[0]["churned"] == 0


def test_revenue_per_person_by_first_channel_rounds_halves_up():
    rows = [row(0, "a", channel="paid_search"), row(10, "a", "purchase", channel="paid_search", value=1001, currency="USD"),
            row(0, "b", channel="paid_search"),
            row(0, "c", channel="email"), row(5, "c", "purchase", channel="email", value=500, currency="USD"), row(9, "c", "purchase", channel="email", value=300, currency="USD")]
    assert an.revenue_per_person(rows) == [
        {"channel": "paid_search", "currency": "USD", "people": 2, "revenue_minor": 1001, "per_person_minor": 501},
        {"channel": "email", "currency": "USD", "people": 1, "revenue_minor": 800, "per_person_minor": 800}]


def test_rows_from_records_reads_the_database_column_names():
    record = {"event_id": "e" * 16, "name": "purchase", "anonymous_id": "a" * 8, "user_id": None, "occurred_at": T0, "channel": "email", "source": "s", "medium": "m", "campaign": "c", "click_id": None,
              "value_minor": 5, "currency": "USD"}
    assert an.rows_from_records([record]) == [Row("e" * 16, "purchase", "a" * 8, None, T0, "email", "s", "m", "c", None, 5, "USD")]
