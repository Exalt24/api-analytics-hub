"""The spend anomaly detector and the throttle decision, over a GENERATED Azure Cost Management style export (no Azure subscription was used).

The export is built with the column names of Microsoft's saved cost details page. Hand worked cases pin each rule; seeded worlds compare `detect` and `decide` with a reference written
separately here (it shares no code with app/orchestration/spend.py) over random quiet and spiky months, with the rows shuffled and split across services; and each rule has a mutation guard in
tests/mutation_check_orchestration.py.
"""
from __future__ import annotations

import io
import random
import sys
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.orchestration import spend  # noqa: E402
from app.orchestration.spend import AgentBudget, ExportError, decide, detect, read_export  # noqa: E402

HEADER = "Date,SubscriptionId,ResourceGroup,ServiceName,MeterCategory,CostInBillingCurrency,BillingCurrency,ChargeType\n"


def export_of(days: dict[date, int], *, fmt: str = "iso", currency: str = "USD", split: int = 1, rng: random.Random | None = None, header: str = HEADER) -> str:
    rows = []
    for day, cents in days.items():
        parts = [cents // split] * (split - 1) + [cents - cents // split * (split - 1)]
        for n, part in enumerate(parts):
            text = day.isoformat() if fmt == "iso" else day.strftime("%m/%d/%Y")
            rows.append("%s,sub-1,rg-%d,Service%d,Cat,%s,%s,Usage" % (text, n, n, Decimal(part) / 100, currency))
    if rng:
        rng.shuffle(rows)
    return header + "\n".join(rows) + "\n"


def month(values: list[int], start: date = date(2026, 11, 1)) -> dict[date, int]:
    return {start + timedelta(days=i): v for i, v in enumerate(values)}


# ---------------------------------------------------------------- reading

def test_both_date_formats_and_the_older_column_names_are_read():
    iso = read_export(export_of(month([1000, 2000])))
    us = read_export(export_of(month([1000, 2000]), fmt="us"))
    assert iso.daily == us.daily == {date(2026, 11, 1): 1000, date(2026, 11, 2): 2000}
    old = read_export("UsageDateTime,PreTaxCost,Currency\n2026-11-01,1.50,EUR\n")
    assert old.daily == {date(2026, 11, 1): 150} and old.currency == "EUR"


def test_rows_of_one_day_are_summed_and_grouped_by_service():
    export = read_export(export_of(month([1000, 2000]), split=2))
    assert export.daily[date(2026, 11, 1)] == 1000 and set(export.by_group) == {"Service0", "Service1"} and export.rows == 4


def test_money_is_rounded_half_up_to_whole_cents_and_a_refund_is_negative():
    export = read_export("Date,CostInBillingCurrency\n2026-11-01,0.005\n2026-11-01,0.004\n2026-11-02,-2.50\n")
    assert export.daily == {date(2026, 11, 1): 1, date(2026, 11, 2): -250}


@pytest.mark.parametrize("text,needle", [
    ("Date,Other\n2026-11-01,1\n", "no cost column"),
    ("Cost,Other\n1,1\n", "no date column"),
    (HEADER, "no rows"),
    ("Date,Cost\n11-2026,1\n", "not a date"),
    ("Date,Cost\n2026-11-01,abc\n", "not an amount"),
    ("Date,Cost\n2026-11-01,NaN\n", "not a finite amount"),
    ("Date,Cost,BillingCurrency\n2026-11-01,1,USD\n2026-11-02,1,EUR\n", "mixes currencies"),
])
def test_a_file_this_reader_does_not_understand_is_refused_with_a_reason(text, needle):
    with pytest.raises(ExportError) as err:
        read_export(text)
    assert needle in str(err.value)


def test_a_byte_order_mark_and_blank_lines_are_tolerated():
    assert read_export("﻿Date,Cost\n2026-11-01,1\n,\n\n2026-11-02,2\n").daily == {date(2026, 11, 1): 100, date(2026, 11, 2): 200}


# ---------------------------------------------------------------- detecting

QUIET = [1000, 1100, 900, 1050, 950, 1000, 1020]


def test_a_spike_at_twice_the_baseline_is_flagged_and_just_under_is_not():
    days = month(QUIET + [2000])
    assert [f.day for f in detect(days)] == [date(2026, 11, 8)]
    assert detect(month(QUIET + [1999])) == []


def test_the_baseline_is_the_median_so_one_earlier_spike_does_not_hide_the_next():
    days = month(QUIET[:5] + [9000] + [1000] + [3000])
    assert [f.day.day for f in detect(days)] == [6, 8]


def test_the_floor_stops_a_cheap_day_from_being_a_spike():
    assert detect(month([10, 10, 10, 10, 10, 10, 10, 40])) == []
    assert len(detect(month([10, 10, 10, 10, 10, 10, 10, 40]), floor=20)) == 1


def test_a_day_with_no_row_counts_as_a_day_of_zero_spend_not_a_gap():
    days = month([1000] * 5)
    days[date(2026, 11, 10)] = 1000  # five empty days in between
    series = spend.fill_days(days)
    assert len(series) == 10 and series[5][1] == 0
    flags = detect(days, window=5)
    assert flags and flags[-1].day == date(2026, 11, 10) and flags[-1].baseline == 0


def test_there_is_no_flag_until_enough_history_exists():
    assert detect(month([100, 100, 100, 100, 9000])) == []
    assert len(detect(month([100, 100, 100, 100, 100, 9000]))) == 1


def test_the_window_looks_back_only_that_many_days():
    days = month([5000] * 10 + [1000] * 7 + [2500])
    assert [f.day for f in detect(days, window=7)] == [date(2026, 11, 18)]
    assert detect(days, window=17) == []


def test_bad_parameters_are_refused():
    for kw in ({"window": 0}, {"ratio": 1.0}, {"min_history": 0}):
        with pytest.raises(ValueError):
            detect(month(QUIET), **kw)


def test_the_median_of_an_even_count_is_floored_even_for_negative_days():
    assert spend.median_int([1, 2]) == 1 and spend.median_int([-3, -2]) == -3 and spend.median_int([5]) == 5 and spend.median_int([9, 1, 5]) == 5


def test_flags_name_the_services_that_caused_them_the_biggest_first():
    days = month([0] * 8)
    small = {d: 1000 for d in days}
    big = {d: 1000 for d in days}
    quiet = {d: 1000 for d in days}
    small[date(2026, 11, 8)] = 3000
    big[date(2026, 11, 8)] = 9000
    export = spend.Export("USD", {d: small[d] + big[d] + quiet[d] for d in days}, {"Storage": small, "Compute": big, "Network": quiet})
    worst = spend.worst_groups(export, date(2026, 11, 8))
    assert [name for name, _ in worst] == ["Compute", "Storage"]


# ---------------------------------------------------------------- deciding

BUDGET = AgentBudget(monthly_cap=100_000)


def test_a_quiet_month_is_allowed_with_no_cap():
    d = decide(month(QUIET), BUDGET)
    assert d.action == "allow" and d.daily_cap is None and d.reasons == () and spend.decision_exit_code(d) == 0


def test_a_spike_below_the_pause_ratio_is_capped_at_a_multiple_of_the_baseline():
    d = decide(month(QUIET + [3000]), BUDGET)
    assert d.action == "cap" and d.daily_cap == int(1000 * 1.5) and spend.decision_exit_code(d) == 10 and "3.0 times" in d.reasons[0]


def test_a_runaway_at_five_times_the_baseline_pauses_the_agent():
    d = decide(month(QUIET + [5000]), BUDGET)
    assert d.action == "pause" and d.daily_cap == 0 and spend.decision_exit_code(d) == 20


def test_reaching_the_monthly_cap_pauses_even_a_quiet_day():
    d = decide(month(QUIET + [1000]), AgentBudget(monthly_cap=8000))
    assert d.action == "pause" and "monthly cap" in d.reasons[0] and d.month_to_date == 8020


def test_a_month_to_date_exactly_at_the_cap_pauses_and_one_cent_under_does_not():
    assert decide(month(QUIET + [1000]), AgentBudget(monthly_cap=8020)).action == "pause"
    assert decide(month(QUIET + [1000]), AgentBudget(monthly_cap=8021)).action != "pause"


def test_a_month_that_projects_past_the_cap_is_capped_to_what_is_left_per_remaining_day():
    days = month([1000] * 10)  # 10,000 in 10 days: projects to 30,000 for a 30 day month
    d = decide(days, AgentBudget(monthly_cap=20_000))
    assert d.action == "cap" and d.daily_cap == (20_000 - 10_000) // 20 and "projects" in d.reasons[-1]


def test_a_flagged_day_and_a_projection_take_the_stricter_cap():
    days = month([1000] * 9 + [3000])
    d = decide(days, AgentBudget(monthly_cap=15_000))
    assert d.action == "cap" and d.daily_cap == min(1500, (15_000 - 12_000) // 20)


def test_a_flagged_day_is_capped_at_its_own_ratio_when_the_month_leaves_a_roomier_budget():
    days = month([5000] * 10 + [1000] * 8 + [3000])
    d = decide(days, AgentBudget(monthly_cap=90_000))
    assert d.action == "cap" and d.daily_cap == 1500 and len(d.reasons) == 2


def test_a_first_day_of_spend_after_a_zero_baseline_is_capped_at_the_floor_and_not_paused():
    days = month([0] * 7 + [900])
    d = decide(days, BUDGET)
    assert d.action == "cap" and d.daily_cap == 500 and "far above" in d.reasons[0]


def test_only_the_latest_day_is_decided_an_old_spike_is_history():
    d = decide(month(QUIET + [9000, 1000, 1000, 1000]), BUDGET)
    assert d.action == "allow"


def test_the_month_to_date_counts_only_the_month_of_the_latest_day():
    days = {**month([100_000] * 3, date(2026, 10, 29)), **month([100] * 5, date(2026, 11, 1))}
    assert decide(days, BUDGET).month_to_date == 500


# ---------------------------------------------------------------- seeded worlds against a reference

def reference_flags(series: list[int], window: int, ratio: float, floor: int, min_history: int) -> list[int]:
    out = []
    for i, cost in enumerate(series):
        hist = sorted(series[max(0, i - window):i])
        if len(hist) < min_history:
            continue
        n = len(hist)
        base = hist[n // 2] if n % 2 else (hist[n // 2 - 1] + hist[n // 2]) // 2
        if cost > base and cost >= base * ratio and cost - base >= floor:
            out.append(i)
    return out


def world(seed: int):
    rng = random.Random(seed)
    n = rng.randint(8, 40)
    base = rng.choice([800, 3000, 20000])
    values = [max(0, int(base * rng.uniform(0.7, 1.3))) for _ in range(n)]
    for _ in range(rng.randint(0, 3)):
        values[rng.randrange(n)] = int(base * rng.uniform(1.0, 8.0))
    for i in range(n):
        if rng.random() < 0.08:
            values[i] = 0
    params = {"window": rng.choice([3, 5, 7, 14]), "ratio": rng.choice([1.5, 2.0, 3.0]), "floor": rng.choice([0, 500, 2000]), "min_history": rng.choice([1, 3, 5])}
    return rng, values, params


@pytest.mark.parametrize("seed", range(250))
def test_detect_agrees_with_the_reference_however_the_rows_are_ordered_or_split(seed):
    rng, values, params = world(seed)
    days = month(values)
    text = export_of(days, fmt=rng.choice(["iso", "us"]), split=rng.choice([1, 2, 3]), rng=rng)
    got = read_export(text)
    assert got.daily == days
    flagged = [(f.day - date(2026, 11, 1)).days for f in detect(got.daily, **params)]
    series = [got.daily.get(date(2026, 11, 1) + timedelta(days=i), 0) for i in range(max((d - date(2026, 11, 1)).days for d in got.daily) + 1)]
    assert flagged == reference_flags(series, **params)


@pytest.mark.parametrize("seed", range(150))
def test_a_flag_never_fires_on_a_quiet_world_and_always_fires_on_a_planted_spike(seed):
    rng = random.Random(seed)
    base = rng.choice([1000, 5000, 20000])
    quiet = [int(base * rng.uniform(0.85, 1.15)) for _ in range(rng.randint(8, 30))]
    assert detect(month(quiet), ratio=2.0, floor=500) == []
    spiked = quiet + [int(base * rng.uniform(2.6, 9.0))]
    flags = detect(month(spiked), ratio=2.0, floor=500)
    assert [f.day for f in flags] == [date(2026, 11, 1) + timedelta(days=len(quiet))]


@pytest.mark.parametrize("seed", range(150))
def test_decisions_are_ordered_pause_over_cap_over_allow_and_never_exceed_the_cap_rules(seed):
    rng, values, params = world(seed)
    days = month(values)
    cap = rng.choice([30_000, 200_000, 5_000_000])
    budget = AgentBudget(monthly_cap=cap, pause_ratio=rng.choice([3.0, 5.0]), cap_ratio=rng.choice([1.0, 1.5]))
    d = decide(days, budget, **{k: v for k, v in params.items()})
    series = spend.fill_days(days)
    today = series[-1][0]
    mtd = sum(c for dd, c in series if dd.month == today.month)
    assert d.month_to_date == mtd
    if mtd >= cap:
        assert d.action == "pause" and d.daily_cap == 0
    if d.action == "allow":
        assert d.daily_cap is None and d.reasons == ()
    if d.action == "cap":
        assert d.daily_cap is not None and d.daily_cap >= 0 and d.reasons
    if d.action == "pause":
        assert d.daily_cap == 0 and d.reasons


def test_the_command_line_policy_reads_an_export_and_exits_with_the_decision_code(tmp_path):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import spend_throttle  # noqa: E402

    for values, code in ((QUIET + [1000], 0), (QUIET + [3000], 10), (QUIET + [6000], 20)):
        path = tmp_path / "export.csv"
        path.write_text(export_of(month(values)), encoding="utf-8")
        out = tmp_path / "throttle.json"
        assert spend_throttle.main([str(path), "--monthly-cap", "1000000", "--out", str(out)]) == code
        assert out.exists()
    assert spend_throttle.main([str(tmp_path / "missing.csv"), "--monthly-cap", "1"]) == 2
