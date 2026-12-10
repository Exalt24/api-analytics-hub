"""Ad ranking, dead-ad management and winner scaling against the stand-in in app/connectors/meta_ads_write_fake.py (written from docs/vendor-contract/meta-marketing).

What is pinned here, each by a test a guard in tests/mutation_check_commerce_tools.py breaks the code under:
  * an insights row becomes exact integer minor units; a float, a missing field or a doubled purchase entry is refused; a row with no `actions` list is not read as zero purchases;
  * a LOW-SPEND AD IS NEVER A WINNER and never ranked, however high its ROAS; the sample (purchases, impressions) is enforced the same way; the ranking is by ROAS and stable;
  * DEAD means spend over the threshold in the last N days with no purchase, on an ad that has existed that long, with reported counts; each edge of that rule has a test on both sides;
  * the plan pauses only ACTIVE dead ads and steps each winning ad set once, within the ceiling and the step, in exact integers (100 at 15 percent is 115, not 114);
  * apply is idempotent: a second apply writes nothing, a budget that drifted since the plan is left alone, a lost answer is settled by reading the object, a throttle stops the run;
  * metamorphic and seeded random worlds: scaling every amount and every threshold by k changes no label, shuffling rows changes no label, and no run ever pushes a budget above its ceiling.
"""
from __future__ import annotations

import random
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.connectors.base import UpstreamBroken  # noqa: E402
from app.connectors.meta_ads_write_fake import TOKEN, FakeMetaWrites  # noqa: E402
from app.orchestration.meta_ad_rank import (  # noqa: E402
    DEAD, HOLD, LEARNING, PAUSE_AD, SCALE_ADSET, WINNER, AdDay, AuditLog, Policy, apply_plan, build_plan, collect_days, evaluate, parse_insight_row, read_state)
from app.orchestration.meta_ads_write import MetaAdsWriter  # noqa: E402

ACCOUNT = "1234567"
UNTIL = date(2026, 12, 9)
POLICY = Policy(min_spend=10000, dead_spend=3000, budget_ceiling=100000, min_purchases=5, min_impressions=1000, winner_roas_pct=200, dead_days=3, step_pct=20)
FIXED_NOW = lambda: datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)  # noqa: E731


def day(ad, d, spend, purchases, value, *, adset="S1", impressions=1000, currency="USD"):
    return AdDay(ad, adset, "C1", UNTIL - timedelta(days=d), spend, impressions, purchases, value, currency)


def history(ad, *, spend_per_day, purchases_per_day, value_per_day, days=7, adset="S1", impressions=500):
    return [day(ad, d, spend_per_day, purchases_per_day, value_per_day, adset=adset, impressions=impressions) for d in range(days)]


def label_of(stats, ad):
    return next(s for s in stats if s.ad_id == ad)


# ------------------------------------------------------------------------------------------- parsing
def row(**kw):
    base = {"ad_id": "A1", "adset_id": "S1", "campaign_id": "C1", "date_start": "2026-12-08", "spend": "12.34", "impressions": "900", "account_currency": "USD",
            "actions": [{"action_type": "omni_purchase", "7d_click": "3"}], "action_values": [{"action_type": "omni_purchase", "7d_click": "45.60"}]}
    base.update(kw)
    return base


def test_a_row_is_read_in_exact_minor_units_and_whole_counts():
    d = parse_insight_row(row())
    assert (d.spend, d.value, d.purchases, d.impressions, d.day) == (1234, 4560, 3, 900, date(2026, 12, 8))
    assert parse_insight_row(row(account_currency="JPY", spend="1500", action_values=[{"action_type": "omni_purchase", "7d_click": "9000"}])).spend == 1500  # no minor unit
    assert parse_insight_row(row(spend="0.005")).spend == 1  # half up, never a float


@pytest.mark.parametrize("change", [{"spend": 12.34}, {"spend": "-1"}, {"spend": "abc"}, {"ad_id": ""}, {"adset_id": None}, {"account_currency": ""},
                                    {"actions": [{"action_type": "omni_purchase", "7d_click": "1"}, {"action_type": "omni_purchase", "7d_click": "2"}]},
                                    {"actions": [{"action_type": "omni_purchase", "1d_view": "1"}]}, {"actions": [{"action_type": "omni_purchase", "7d_click": "1.5"}]}])
def test_a_malformed_row_is_refused_not_guessed(change):
    with pytest.raises((UpstreamBroken, ValueError)):
        parse_insight_row(row(**change))


def test_a_row_without_an_actions_list_has_no_purchase_figure_and_a_list_without_the_purchase_type_is_zero():
    d = parse_insight_row({k: v for k, v in row().items() if k not in ("actions", "action_values")})
    assert d.purchases is None and d.value is None
    z = parse_insight_row(row(actions=[{"action_type": "link_click", "7d_click": "9"}], action_values=[]))
    assert z.purchases == 0 and z.value == 0


# ------------------------------------------------------------------------------------------- labels and ranking
def test_a_low_spend_ad_with_a_huge_roas_is_learning_and_never_ranked_above_a_proven_one():
    lucky = history("LUCKY", spend_per_day=500, purchases_per_day=1, value_per_day=5000, days=3)  # spend 1500, 3 sales, ROAS 10x
    proven = history("PROVEN", spend_per_day=3000, purchases_per_day=2, value_per_day=7000)  # spend 21000, 14 sales, ROAS 2.33x
    stats = evaluate(lucky + proven, POLICY, UNTIL)
    assert label_of(stats, "LUCKY").label == LEARNING and label_of(stats, "LUCKY").rank is None
    assert label_of(stats, "PROVEN").label == WINNER and label_of(stats, "PROVEN").rank == 1
    assert [s.ad_id for s in stats] == ["PROVEN", "LUCKY"]


@pytest.mark.parametrize("spend,purchases,impressions,label", [
    (9999, 20, 5000, LEARNING),   # one unit under the minimum spend
    (10000, 20, 5000, WINNER),    # exactly the minimum spend
    (20000, 4, 5000, LEARNING),   # one purchase under the sample
    (20000, 5, 5000, WINNER),
    (20000, 5, 999, LEARNING),    # one impression under
    (20000, 5, 1000, WINNER),
])
def test_each_edge_of_the_evidence_rule_is_exact(spend, purchases, impressions, label):
    rows = [day("A", 0, spend, purchases, spend * 3, impressions=impressions)]
    assert label_of(evaluate(rows, POLICY, UNTIL), "A").label == label


@pytest.mark.parametrize("value,label", [(39999, HOLD), (40000, WINNER), (40001, WINNER)])
def test_the_winner_bar_is_roas_at_or_above_the_percent_in_integers(value, label):
    assert label_of(evaluate([day("A", 0, 20000, 9, value)], POLICY, UNTIL), "A").label == label  # 200 percent of 20000 is 40000


def test_ranking_is_by_roas_then_spend_then_id_and_is_stable():
    ads = (history("A", spend_per_day=3000, purchases_per_day=2, value_per_day=9000) + history("B", spend_per_day=3000, purchases_per_day=2, value_per_day=9000)
           + history("C", spend_per_day=4000, purchases_per_day=2, value_per_day=12000) + history("D", spend_per_day=3000, purchases_per_day=2, value_per_day=12000))
    order = [s.ad_id for s in evaluate(ads, POLICY, UNTIL)]
    assert order == ["D", "C", "A", "B"]  # D 4x; C 3x on more spend than A; A before B on the id
    assert [s.rank for s in evaluate(ads, POLICY, UNTIL)] == [1, 2, 3, 4]
    assert order == [s.ad_id for s in evaluate(list(reversed(ads)), POLICY, UNTIL)]


def test_roas_is_shown_in_basis_points_by_integer_division():
    s = label_of(evaluate([day("A", 0, 30000, 9, 70001)], POLICY, UNTIL), "A")
    assert s.roas_bp == 70001 * 10000 // 30000 and isinstance(s.roas_bp, int)


# ------------------------------------------------------------------------------------------- dead ads
def dead_rows(*, tail_spend_per_day=1000, tail_purchase_day=None, age=7, unreported=False):
    rows = []
    for d in range(age):
        purchases = None if (unreported and d == 0) else (1 if d == tail_purchase_day else 0)
        rows.append(day("X", d, tail_spend_per_day, purchases, 5000 if purchases else 0))
    return rows


def test_dead_is_spend_over_the_threshold_in_the_last_n_days_with_no_purchase():
    assert label_of(evaluate(dead_rows(), POLICY, UNTIL), "X").label == DEAD  # 3 days x 1000 = 3000 = the threshold


def test_one_unit_under_the_dead_spend_is_not_dead():
    rows = dead_rows(tail_spend_per_day=1000)
    rows[0] = day("X", 0, 999, 0, 0)
    assert label_of(evaluate(rows, POLICY, UNTIL), "X").label != DEAD


def test_a_purchase_on_the_oldest_day_of_the_tail_saves_the_ad_and_one_day_older_does_not():
    assert label_of(evaluate(dead_rows(tail_purchase_day=2), POLICY, UNTIL), "X").label != DEAD  # day 2 days back is inside a 3 day tail
    assert label_of(evaluate(dead_rows(tail_purchase_day=3), POLICY, UNTIL), "X").label == DEAD  # 3 days back is outside it


def test_an_ad_younger_than_the_window_is_not_dead_and_a_missing_purchase_list_is_not_read_as_zero():
    assert label_of(evaluate(dead_rows(age=2, tail_spend_per_day=2000), POLICY, UNTIL), "X").label == LEARNING
    assert label_of(evaluate(dead_rows(unreported=True), POLICY, UNTIL), "X").label != DEAD
    lenient = Policy(**{**POLICY.__dict__, "unreported_is_zero": True})
    assert label_of(evaluate(dead_rows(unreported=True), lenient, UNTIL), "X").label == DEAD


def test_the_dead_test_looks_only_at_the_window_ending_on_the_last_day():
    old_waste = [day("Y", d, 5000, 0, 0) for d in range(5, 10)]  # spent a lot, long ago, and nothing since
    assert label_of(evaluate(old_waste, POLICY, UNTIL), "Y").label != DEAD


def test_two_currencies_or_two_rows_for_one_day_are_refused():
    with pytest.raises(ValueError, match="currency"):
        evaluate([day("A", 0, 1, 0, 0), day("B", 0, 1, 0, 0, currency="EUR")], POLICY, UNTIL)
    with pytest.raises(ValueError, match="two rows"):
        evaluate([day("A", 0, 1, 0, 0), day("A", 0, 1, 0, 0)], POLICY, UNTIL)


@pytest.mark.parametrize("bad", [{"min_spend": 0}, {"dead_days": 0}, {"step_pct": -1}, {"winner_roas_pct": 0}, {"dead_spend": True}, {"min_purchases": 1.5}])
def test_a_policy_with_a_nonsense_number_is_refused(bad):
    with pytest.raises(ValueError):
        Policy(**{**POLICY.__dict__, **bad})


# ------------------------------------------------------------------------------------------- the plan
def plan_for(rows, budgets, statuses, policy=POLICY):
    return build_plan(rows, policy, UNTIL, adset_budgets=budgets, ad_status=statuses)


def test_the_plan_pauses_an_active_dead_ad_and_steps_a_winners_ad_set_once():
    rows = dead_rows() + history("W1", spend_per_day=3000, purchases_per_day=2, value_per_day=9000, adset="S2") + history("W2", spend_per_day=3000, purchases_per_day=2, value_per_day=7000, adset="S2")
    plan = plan_for(rows, {"S1": 5000, "S2": 10000}, {"X": "ACTIVE", "W1": "ACTIVE", "W2": "ACTIVE"})
    assert [(a.kind, a.object_id, a.before, a.after) for a in plan.actions] == [(PAUSE_AD, "X", "ACTIVE", "PAUSED"), (SCALE_ADSET, "S2", "10000", "12000")]
    assert "W1" in plan.actions[1].reason  # the top ranked winner is the one named
    assert "PAUSE_AD" in plan.render() and "SCALE_ADSET" in plan.render()


def test_the_step_is_exact_in_integers_and_never_above_the_ceiling():
    rows = history("W", spend_per_day=3000, purchases_per_day=2, value_per_day=9000)
    odd = Policy(**{**POLICY.__dict__, "step_pct": 15})
    assert plan_for(rows, {"S1": 100}, {"W": "ACTIVE"}, odd).actions[0].after == "115"  # floats give 114
    capped = plan_for(rows, {"S1": 95000}, {"W": "ACTIVE"})
    assert capped.actions[0].after == "100000"
    full = plan_for(rows, {"S1": 100000}, {"W": "ACTIVE"})
    assert full.actions == [] and "ceiling" in full.notes[0]
    over = plan_for(rows, {"S1": 120000}, {"W": "ACTIVE"})
    assert over.actions == [] and "ceiling" in over.notes[0]


def test_a_step_larger_than_the_guard_is_noted_not_planned_and_unread_state_plans_nothing():
    rows = history("W", spend_per_day=3000, purchases_per_day=2, value_per_day=9000) + dead_rows()
    big = Policy(**{**POLICY.__dict__, "step_pct": 50})
    plan = plan_for(rows, {"S1": 1000}, {"X": "ACTIVE"}, big)
    assert [a.kind for a in plan.actions] == [PAUSE_AD] and any("more than" in n for n in plan.notes)
    blind = plan_for(rows, {}, {})
    assert blind.actions == [] and len(blind.notes) == 2


def test_a_dead_ad_that_is_already_paused_is_not_planned_again_and_a_learning_ad_is_left_alone():
    rows = dead_rows() + history("L", spend_per_day=100, purchases_per_day=1, value_per_day=5000, days=3, adset="S3")
    plan = plan_for(rows, {"S1": 1000, "S3": 1000}, {"X": "PAUSED", "L": "ACTIVE"})
    assert plan.actions == [] and any("already PAUSED" in n for n in plan.notes)


# ------------------------------------------------------------------------------------------- apply against the stand-in
def seed(server: FakeMetaWrites, writer: MetaAdsWriter):
    cid = writer.create_campaign(ACCOUNT, "Winners", "OUTCOME_SALES", spend_cap=900000, activate=True)
    s1, s2 = server.add_adset(cid, 5000), server.add_adset(cid, 10000)
    ids = {"dead": server.add_ad(s1), "win": server.add_ad(s2), "small": server.add_ad(s2), "s1": s1, "s2": s2, "cid": cid}
    for d in range(7):
        iso = (UNTIL - timedelta(days=d)).isoformat()
        server.add_insight(ids["dead"], iso, "10.00", impressions="800", purchases="0", value="0")
        server.add_insight(ids["win"], iso, "30.00", impressions="900", purchases="2", value="90.00")
        server.add_insight(ids["small"], iso, "1.00", impressions="50", purchases="1", value="50.00")
    return ids


def run(server, **kw):
    writer = MetaAdsWriter(TOKEN, server.url, sleep=lambda s: None, **kw)
    ids = seed(server, writer) if not server.adsets else None
    return writer, ids


def build_from(writer):
    days = collect_days(writer, ACCOUNT, UNTIL - timedelta(days=6), UNTIL)
    budgets, status = read_state(writer, days)
    return build_plan(days, POLICY, UNTIL, adset_budgets=budgets, ad_status=status)


def test_the_account_is_read_planned_and_applied_end_to_end_with_an_audit_row_each():
    with FakeMetaWrites() as server:
        writer, ids = run(server)
        plan = build_from(writer)
        assert [(a.kind, a.object_id) for a in plan.actions] == [(PAUSE_AD, ids["dead"]), (SCALE_ADSET, ids["s2"])]
        assert label_of(plan.stats, ids["small"]).label == LEARNING  # 700 spend, 100x ROAS, never a winner
        before = len(server.requests)
        assert len([r for r in server.requests if r.method == "POST"]) == 1  # only the campaign create so far: planning wrote nothing
        audit = AuditLog()
        res = apply_plan(writer, plan, audit, now=FIXED_NOW)
        assert res.count("APPLIED") == 2 and server.ads[ids["dead"]]["status"] == "PAUSED" and server.adsets[ids["s2"]]["daily_budget"] == 12000
        assert server.adsets[ids["s1"]]["daily_budget"] == 5000 and server.ads[ids["win"]]["status"] == "ACTIVE" and server.ads[ids["small"]]["status"] == "ACTIVE"
        assert [(r.kind, r.outcome, r.before, r.after, r.at) for r in audit.rows] == [(PAUSE_AD, "APPLIED", "ACTIVE", "PAUSED", "2026-12-10T09:00:00+00:00"),
                                                                                       (SCALE_ADSET, "APPLIED", "10000", "12000", "2026-12-10T09:00:00+00:00")]


def test_a_second_apply_of_the_same_plan_writes_nothing():
    with FakeMetaWrites() as server:
        writer, ids = run(server)
        plan = build_from(writer)
        audit = AuditLog()
        apply_plan(writer, plan, audit)
        posts = len([r for r in server.requests if r.method == "POST"])
        again = apply_plan(writer, plan, audit)
        assert again.skipped == [a.key for a in plan.actions] and again.rows == [] and len([r for r in server.requests if r.method == "POST"]) == posts
        assert server.adsets[ids["s2"]]["daily_budget"] == 12000 and len(audit.rows) == 2


def test_a_plan_rebuilt_the_same_day_does_not_step_the_budget_twice_but_the_next_day_may():
    with FakeMetaWrites() as server:
        writer, ids = run(server)
        audit = AuditLog()
        apply_plan(writer, build_from(writer), audit)
        again = apply_plan(writer, build_from(writer), audit)  # a rebuilt plan reads 12000 and plans 14400, under the same key
        assert again.rows == [] and server.adsets[ids["s2"]]["daily_budget"] == 12000


def test_an_audit_file_carries_the_settled_keys_across_a_restart(tmp_path):
    with FakeMetaWrites() as server:
        writer, ids = run(server)
        plan = build_from(writer)
        apply_plan(writer, plan, AuditLog(tmp_path / "audit.jsonl"))
        posts = len([r for r in server.requests if r.method == "POST"])
        res = apply_plan(writer, plan, AuditLog(tmp_path / "audit.jsonl"))
        assert res.rows == [] and len(res.skipped) == 2 and len([r for r in server.requests if r.method == "POST"]) == posts


def test_a_budget_that_moved_since_the_plan_is_left_alone_and_recorded_as_drifted():
    with FakeMetaWrites() as server:
        writer, ids = run(server)
        plan = build_from(writer)
        server.adsets[ids["s2"]]["daily_budget"] = 40000  # someone raised it by hand after the plan
        res = apply_plan(writer, plan, AuditLog())
        assert res.count("DRIFTED") == 1 and server.adsets[ids["s2"]]["daily_budget"] == 40000 and server.ads[ids["dead"]]["status"] == "PAUSED"


def test_an_ad_paused_by_hand_after_the_plan_is_recorded_already_and_not_written():
    with FakeMetaWrites() as server:
        writer, ids = run(server)
        plan = build_from(writer)
        server.ads[ids["dead"]]["status"] = "PAUSED"
        posts = len([r for r in server.requests if r.method == "POST"])
        res = apply_plan(writer, plan, AuditLog())
        assert res.count("ALREADY") == 1 and len([r for r in server.requests if r.method == "POST"]) == posts + 1  # only the budget step was written


def test_a_step_whose_answer_was_lost_is_settled_by_reading_the_budget_and_never_stepped_twice():
    with FakeMetaWrites() as server:
        writer, ids = run(server)
        plan = build_from(writer)
        audit = AuditLog()
        server.lose_answers = 2  # both writes apply, and neither answer arrives
        first = apply_plan(writer, plan, audit)
        assert first.count("UNKNOWN") == 2 and server.adsets[ids["s2"]]["daily_budget"] == 12000 and server.ads[ids["dead"]]["status"] == "PAUSED"
        second = apply_plan(writer, plan, audit)
        assert second.count("ALREADY") == 2 and second.count("APPLIED") == 0 and server.adsets[ids["s2"]]["daily_budget"] == 12000


def test_a_throttle_stops_the_run_and_the_next_apply_finishes_it():
    with FakeMetaWrites() as server:
        writer, ids = run(server, max_wait=1.0)
        plan = build_from(writer)
        audit = AuditLog()
        server.throttle(1, minutes=30)
        first = apply_plan(writer, plan, audit)
        assert first.stopped_by is not None and first.count("DEFERRED") == 1 and first.count("APPLIED") == 0
        second = apply_plan(writer, plan, audit)
        assert second.stopped_by is None and second.count("APPLIED") == 2 and server.adsets[ids["s2"]]["daily_budget"] == 12000


def test_the_insights_are_read_to_the_last_page_with_the_ad_level_parameters():
    with FakeMetaWrites() as server:
        writer, ids = run(server)
        for d in range(700):
            server.add_insight(ids["win"], (date(2025, 1, 1) + timedelta(days=d)).isoformat(), "1.00")
        days = collect_days(writer, ACCOUNT, date(2025, 1, 1), date(2026, 12, 31))
        assert len(days) == 700 + 7 * 3 and sum(1 for d in days if d.purchases is None) == 700
        calls = [r for r in server.requests if r.path.endswith("/insights")]
        assert len(calls) == 2 and calls[0].query["level"] == "ad" and calls[0].query["time_increment"] == "1" and "7d_click" in calls[0].query["action_attribution_windows"]


# ------------------------------------------------------------------------------------------- metamorphic and random worlds
def random_world(rng: random.Random):
    rows = []
    for a in range(rng.randint(2, 9)):
        age = rng.randint(1, 10)
        base = rng.choice([100, 500, 2000, 6000])
        conv = rng.choice([0, 0, 1, 2, 4])
        worth = rng.choice([1000, 3000, 9000])
        for d in range(age):
            spend = rng.choice([0, base, base * 2])
            sales = None if rng.random() < 0.08 else (conv if spend else 0)
            rows.append(AdDay("A%d" % a, "S%d" % (a % 3), "C1", UNTIL - timedelta(days=d), spend, rng.choice([0, 200, 900]), sales, None if sales is None else sales * worth, "USD"))
    return rows


def scaled(rows, k):
    return [AdDay(r.ad_id, r.adset_id, r.campaign_id, r.day, r.spend * k, r.impressions, r.purchases, None if r.value is None else r.value * k, r.currency) for r in rows]


@pytest.mark.parametrize("seed", range(60))
def test_random_worlds_obey_the_ranking_rules_and_scaling_every_amount_changes_no_label(seed):
    rng = random.Random(seed)
    rows = random_world(rng)
    stats = evaluate(rows, POLICY, UNTIL)
    ranked = [s for s in stats if s.rank is not None]
    assert [s.rank for s in ranked] == list(range(1, len(ranked) + 1))
    for a, b in zip(ranked, ranked[1:]):
        assert a.value * b.spend >= b.value * a.spend, "ROAS order broken"
    for s in stats:
        if s.label == WINNER:
            assert s.spend >= POLICY.min_spend and s.purchases >= POLICY.min_purchases and s.impressions >= POLICY.min_impressions and s.value * 100 >= POLICY.winner_roas_pct * s.spend
        if s.label == LEARNING:
            assert s.rank is None or (s.spend >= POLICY.min_spend and s.purchases >= POLICY.min_purchases)
        if s.rank is not None:
            assert s.label in (WINNER, HOLD, DEAD)
    # shuffling the rows changes nothing, and neither does multiplying every amount and every money threshold by the same k
    shuffled = list(rows)
    rng.shuffle(shuffled)
    assert [(s.ad_id, s.label, s.rank) for s in evaluate(shuffled, POLICY, UNTIL)] == [(s.ad_id, s.label, s.rank) for s in stats]
    k = rng.choice([2, 3, 7])
    big = Policy(**{**POLICY.__dict__, "min_spend": POLICY.min_spend * k, "dead_spend": POLICY.dead_spend * k})
    assert [(s.ad_id, s.label, s.rank) for s in evaluate(scaled(rows, k), big, UNTIL)] == [(s.ad_id, s.label, s.rank) for s in stats]


@pytest.mark.parametrize("seed", range(40))
def test_random_runs_never_pass_the_ceiling_or_step_an_ad_set_twice_in_a_day(seed):
    rng = random.Random(seed)
    ceiling = rng.choice([6000, 12000, 100000])
    policy = Policy(**{**POLICY.__dict__, "budget_ceiling": ceiling, "step_pct": rng.choice([5, 10, 15, 20])})
    with FakeMetaWrites() as server:
        writer = MetaAdsWriter(TOKEN, server.url, sleep=lambda s: None, max_wait=rng.choice([1.0, 600.0]))
        cid = writer.create_campaign(ACCOUNT, "W", "OUTCOME_SALES", spend_cap=900000, activate=True)
        adsets = [server.add_adset(cid, rng.choice([1000, 4999, 5000, 9000, 11000])) for _ in range(rng.randint(1, 3))]
        start = {s: server.adsets[s]["daily_budget"] for s in adsets}
        for _ in range(rng.randint(2, 6)):
            ad = server.add_ad(rng.choice(adsets))
            dead = rng.random() < 0.4
            for d in range(7):
                iso = (UNTIL - timedelta(days=d)).isoformat()
                if dead:
                    server.add_insight(ad, iso, "10.00", impressions="800", purchases="0", value="0")
                else:
                    server.add_insight(ad, iso, "30.00", impressions="900", purchases="2", value=rng.choice(["90.00", "30.00"]))
        days = collect_days(writer, ACCOUNT, UNTIL - timedelta(days=6), UNTIL)
        budgets, status = read_state(writer, days)
        plan = build_plan(days, policy, UNTIL, adset_budgets=budgets, ad_status=status)
        audit = AuditLog()
        for _ in range(rng.randint(1, 4)):
            for _ in range(rng.randint(0, 2)):
                if rng.random() < 0.5:
                    server.lose_answers += 1
                else:
                    server.throttle(1, minutes=rng.choice([0.5, 30]))
            apply_plan(writer, plan, audit)
        server.lose_answers = 0
        server._throttle.clear()
        apply_plan(writer, plan, audit)
        for s in adsets:
            now = server.adsets[s]["daily_budget"]
            assert now <= max(ceiling, start[s]), "ad set %s went past its ceiling" % s
            planned = [a for a in plan.actions if a.kind == SCALE_ADSET and a.object_id == s]
            assert now == (int(planned[0].after) if planned else start[s]), "an ad set was stepped other than once by the plan"
        for a in plan.actions:
            if a.kind == PAUSE_AD:
                assert server.ads[a.object_id]["status"] == "PAUSED"
        assert len({r.key for r in audit.rows if r.outcome == "APPLIED"}) == len([r for r in audit.rows if r.outcome == "APPLIED"]), "a key was applied twice"


# ------------------------------------------------------------------------------------------- the edges the guards pinned late
def test_an_ad_whose_first_day_is_the_first_day_of_the_window_is_old_enough_to_be_dead_first_day_is_the_window_start():
    rows = [day("X", d, 1000, 0, 0) for d in range(3)]  # exactly dead_days of history, first day == the start of the tail
    assert label_of(evaluate(rows, POLICY, UNTIL), "X").label == DEAD
    assert label_of(evaluate(rows[:2], POLICY, UNTIL), "X").label != DEAD  # one day short of the window


def test_an_ad_with_a_spend_day_that_reports_no_purchase_list_is_learning_not_a_winner_unreported_day():
    rows = [day("W", d, 3000, 2, 9000) for d in range(7)]
    assert label_of(evaluate(rows, POLICY, UNTIL), "W").label == WINNER
    rows[5] = day("W", 5, 3000, None, None)
    s = label_of(evaluate(rows, POLICY, UNTIL), "W")
    assert s.label == LEARNING and "not reported" in s.reason and s.rank is None


def test_a_dead_ad_whose_status_was_not_read_gets_a_note_and_no_pause_unread_status_note():
    plan = plan_for(dead_rows(), {"S1": 1000}, {})
    assert plan.actions == [] and plan.notes == ["ad X is dead but its status was not read; no pause planned"]


def test_an_ad_found_paused_is_settled_in_the_audit_and_a_second_apply_skips_it_already_is_settled():
    with FakeMetaWrites() as server:
        writer, ids = run(server)
        server.ads[ids["dead"]]["status"] = "PAUSED"
        plan = build_plan(collect_days(writer, ACCOUNT, UNTIL - timedelta(days=6), UNTIL), POLICY, UNTIL, adset_budgets={"S2": 10000}, ad_status={ids["dead"]: "ACTIVE"})
        audit = AuditLog()
        first = apply_plan(writer, plan, audit)
        assert first.count("ALREADY") == 1 and audit.settled(plan.actions[0].key)
        second = apply_plan(writer, plan, audit)
        assert second.rows == [] and second.skipped == [plan.actions[0].key] and len(audit.rows) == len(first.rows)


def test_the_next_day_is_a_new_key_and_steps_again_but_the_same_day_does_not_next_day_new_key():
    with FakeMetaWrites() as server:
        writer, ids = run(server)
        audit = AuditLog()
        apply_plan(writer, build_from(writer), audit)
        assert server.adsets[ids["s2"]]["daily_budget"] == 12000
        server.add_insight(ids["win"], (UNTIL + timedelta(days=1)).isoformat(), "30.00", impressions="900", purchases="2", value="90.00")
        tomorrow = UNTIL + timedelta(days=1)
        days = collect_days(writer, ACCOUNT, tomorrow - timedelta(days=6), tomorrow)
        budgets, status = read_state(writer, days)
        plan = build_plan(days, POLICY, tomorrow, adset_budgets=budgets, ad_status=status)
        steps = [a for a in plan.actions if a.kind == SCALE_ADSET]
        assert len(steps) == 1 and steps[0].key.startswith(tomorrow.isoformat())
        res = apply_plan(writer, plan, audit)
        assert res.count("APPLIED") >= 1 and server.adsets[ids["s2"]]["daily_budget"] == 14400
