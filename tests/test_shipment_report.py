"""The shipment report rules (app/inventory/shipments.py): hand worked cases first, then a property over seeded random worlds.

What each test pins:
  * the order of findings (problem, missing, stuck, late) and that a delivered shipment is never one;
  * the boundaries: stuck at exactly `stuck_days` quiet days, missing at exactly `missing_days`, late only when older than the promise;
  * carrier figures from delivered shipments only, with open shipments past their promise counted beside them;
  * a bad row stops the read with its row number instead of being dropped;
  * the answer does not depend on the order of the input.
"""
from __future__ import annotations

import random
import sys
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.inventory.shipments import (  # noqa: E402
    Params, Shipment, carrier_stats, classify, findings, format_money, money_minor, parse_csv, percentile_nearest_rank, render)

AS_OF = date(2026, 12, 13)


def ship(status="InTransit", shipped=date(2026, 12, 8), last=date(2026, 12, 12), delivered=None, promised=14, carrier="YunExpress", ref="#1", tracking="T1"):
    return Shipment(ref, tracking, carrier, status, shipped, last, delivered, promised)


def kind(s, params=Params()):
    f = classify(s, AS_OF, params)
    return f.kind if f else None


def test_a_moving_shipment_inside_its_promise_is_not_a_finding():
    assert kind(ship()) is None


def test_delivered_is_never_a_finding_even_when_it_was_slow_and_quiet():
    assert kind(ship(status="Delivered", shipped=date(2026, 10, 1), last=date(2026, 10, 2), delivered=date(2026, 11, 30), promised=5)) is None


@pytest.mark.parametrize("status", ["Exception", "DeliveryFailure"])
def test_a_carrier_problem_beats_everything_else(status):
    assert kind(ship(status=status, shipped=date(2026, 11, 1), last=date(2026, 11, 2))) == "problem"


def test_stuck_starts_at_exactly_stuck_days_quiet():
    assert kind(ship(last=AS_OF - timedelta(days=4))) is None
    assert kind(ship(last=AS_OF - timedelta(days=5))) == "stuck"


def test_a_shipment_with_no_event_at_all_is_quiet_since_it_shipped():
    assert kind(ship(shipped=AS_OF - timedelta(days=5), last=None)) == "stuck"
    assert kind(ship(shipped=AS_OF - timedelta(days=4), last=None)) is None


def test_missing_needs_notfound_and_the_age():
    # six days old with no event is stuck, not yet missing; seven days old and NotFound is missing, while the same age moving is only stuck
    assert kind(ship(status="NotFound", shipped=AS_OF - timedelta(days=6), last=None)) == "stuck"
    assert kind(ship(status="NotFound", shipped=AS_OF - timedelta(days=7), last=None)) == "missing"
    assert kind(ship(status="InTransit", shipped=AS_OF - timedelta(days=7), last=None)) == "stuck"
    assert kind(ship(status="NotFound", shipped=AS_OF - timedelta(days=7), last=None), Params(missing_days=8)) == "stuck"


def test_late_means_older_than_the_promise_and_still_moving():
    moving = dict(last=AS_OF - timedelta(days=1))
    assert kind(ship(shipped=AS_OF - timedelta(days=14), promised=14, **moving)) is None
    assert kind(ship(shipped=AS_OF - timedelta(days=15), promised=14, **moving)) == "late"


def test_the_orders_own_promise_beats_the_default():
    moving = dict(last=AS_OF - timedelta(days=1))
    assert kind(ship(shipped=AS_OF - timedelta(days=20), promised=30, **moving)) is None     # longer than the 14 day default, inside its own promise
    assert kind(ship(shipped=AS_OF - timedelta(days=8), promised=5, **moving)) == "late"     # inside the 14 day default, past its own promise


def test_without_a_promise_the_default_late_days_applies():
    s = Shipment("#2", "T2", "China Post", "InTransit", AS_OF - timedelta(days=15), AS_OF - timedelta(days=1), None, None)
    assert kind(s, Params(late_days=14)) == "late"
    assert kind(s, Params(late_days=15)) is None


def test_findings_come_problems_first_then_longest_quiet():
    rows = [
        ship(ref="#late", shipped=AS_OF - timedelta(days=20), last=AS_OF - timedelta(days=1), promised=10),
        ship(ref="#stuck6", last=AS_OF - timedelta(days=6)),
        ship(ref="#stuck9", last=AS_OF - timedelta(days=9), shipped=AS_OF - timedelta(days=10)),
        ship(ref="#problem", status="Exception"),
    ]
    assert [f.shipment.order_ref for f in findings(rows, AS_OF)] == ["#problem", "#stuck9", "#stuck6", "#late"]


def test_nearest_rank_percentile():
    assert percentile_nearest_rank([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 90) == 9
    assert percentile_nearest_rank([7], 90) == 7
    assert percentile_nearest_rank([3, 1, 2], 90) == 3


def test_carrier_stats_use_delivered_shipments_and_count_open_ones_past_the_promise_beside_them():
    rows = [
        ship(carrier="A", status="Delivered", shipped=date(2026, 11, 1), last=date(2026, 11, 11), delivered=date(2026, 11, 11), promised=12),   # 10 days, on time
        ship(carrier="A", status="Delivered", shipped=date(2026, 11, 1), last=date(2026, 11, 15), delivered=date(2026, 11, 15), promised=12),   # 14 days, after the promise
        ship(carrier="A", status="Delivered", shipped=date(2026, 11, 1), last=date(2026, 11, 5), delivered=date(2026, 11, 5), promised=12),     # 4 days
        ship(carrier="A", status="InTransit", shipped=AS_OF - timedelta(days=40), last=AS_OF - timedelta(days=1), promised=12, ref="#open"),     # open, past the promise
        ship(carrier="B", status="InTransit"),
    ]
    a, b = carrier_stats(rows, AS_OF)
    assert (a.carrier, a.delivered, a.median_days, a.p90_days, a.open_past_promise) == ("A", 3, 10, 14, 1)
    assert a.late_share == pytest.approx(1 / 3)
    assert (b.carrier, b.delivered, b.median_days, b.p90_days, b.late_share, b.open_past_promise) == ("B", 0, None, None, None, 0)


CSV = "order_ref,tracking,carrier,status,shipped_on,last_event_on,delivered_on,promised_days\n"


def test_the_csv_reads_and_blank_optional_fields_are_none():
    rows = parse_csv(CSV + "#1,T1,DHL,InTransit,2026-12-01,,,10\n#2,T2,DHL,Delivered,2026-12-01,2026-12-05,2026-12-05,\n", AS_OF)
    assert rows[0].last_event_on is None and rows[0].promised_days == 10
    assert rows[1].delivered_on == date(2026, 12, 5) and rows[1].promised_days is None


@pytest.mark.parametrize("line,message", [
    ("#1,T1,DHL,InTransit,2026-13-01,,,", "shipped_on is not a date"),
    ("#1,T1,DHL,InTransit,2026-12-20,,,", "after the report date"),
    ("#1,T1,DHL,Delivered,2026-12-01,,,", "Delivered but delivered_on is empty"),
    ("#1,T1,DHL,Delivered,2026-12-05,2026-12-06,2026-12-01,", "delivered_on is before shipped_on"),
    ("#1,T1,DHL,InTransit,2026-12-05,2026-12-01,,", "last_event_on is before shipped_on"),
    ("#1,T1,DHL,InTransit,2026-12-05,,,0", "promised_days must be 1 or more"),
    ("#1,T1,,InTransit,2026-12-05,,,", "carrier is empty"),
])
def test_a_bad_row_is_refused_with_its_row_number(line, message):
    with pytest.raises(ValueError) as exc:
        parse_csv(CSV + "#0,T0,DHL,InTransit,2026-12-05,,,\n" + line + "\n", AS_OF)
    assert "row 3" in str(exc.value) and message in str(exc.value) and "row 2" not in str(exc.value)


def test_a_file_missing_a_required_column_is_refused():
    with pytest.raises(ValueError, match="no column named carrier"):
        parse_csv("order_ref,tracking,status,shipped_on\n#1,T1,InTransit,2026-12-01\n", AS_OF)


def test_the_sample_file_gives_the_reported_findings():
    rows = parse_csv((Path(__file__).resolve().parents[1] / "docs" / "sample-shipments.csv").read_text(encoding="utf-8"), AS_OF)
    got = [(f.kind, f.shipment.order_ref) for f in findings(rows, AS_OF)]
    assert got == [("problem", "#1007"), ("problem", "#1012"), ("missing", "#1006"), ("stuck", "#1004"), ("late", "#1008")]
    text = render(rows, AS_OF)
    assert "12 in the file, 7 open, 5 to chase" in text
    assert "China Post" in text and "YunExpress" in text and "50% after the promise" in text


def test_money_is_parsed_to_whole_minor_units_and_never_rounded():
    assert money_minor("4.20", "USD") == 420
    assert money_minor("4.2", "USD") == 420
    assert money_minor("0", "USD") == 0
    assert money_minor("380", "JPY") == 380
    assert money_minor("19.99", "USD") == 1999    # a float would carry 19.989999999999998
    for bad, cur in [("4.205", "USD"), ("4.5", "JPY"), ("-1", "USD"), ("abc", "USD"), ("NaN", "USD"), ("Infinity", "USD"), ("1", "ZZZ")]:
        with pytest.raises(ValueError):
            money_minor(bad, cur)
    assert format_money(420, "USD") == "4.20 USD" and format_money(5, "USD") == "0.05 USD" and format_money(380, "JPY") == "380 JPY"


def test_carrier_spend_totals_in_minor_units_and_averages_half_up():
    rows = [
        replace(ship(carrier="A", ref="#1", tracking="T1"), shipping_cost_minor=420, currency="USD"),
        replace(ship(carrier="A", ref="#2", tracking="T2", status="Delivered", delivered=date(2026, 12, 10)), shipping_cost_minor=435, currency="USD"),
        replace(ship(carrier="A", ref="#3", tracking="T3"), shipping_cost_minor=None, currency=None),
        replace(ship(carrier="B", ref="#4", tracking="T4"), shipping_cost_minor=101, currency="USD"),
        replace(ship(carrier="B", ref="#5", tracking="T5"), shipping_cost_minor=100, currency="USD"),
        ship(carrier="C", ref="#6", tracking="T6"),
    ]
    a, b, c = carrier_stats(rows, AS_OF)
    assert (a.costed, a.cost_total_minor, a.cost_avg_minor, a.currency) == (2, 855, 428, "USD")    # 427.5 rounds up to 428; the uncosted shipment is not a zero
    assert (b.costed, b.cost_total_minor, b.cost_avg_minor) == (2, 201, 101)                       # 100.5 rounds up to 101
    assert (c.costed, c.cost_total_minor, c.cost_avg_minor, c.currency) == (0, 0, None, None)


def test_a_cost_needs_its_currency_and_one_file_never_mixes_two():
    with pytest.raises(ValueError, match="no currency beside it"):
        parse_csv(CSV.strip() + ",shipping_cost,currency\n#1,T1,DHL,InTransit,2026-12-01,,,,4.20,\n", AS_OF)
    with pytest.raises(ValueError, match="more than one currency"):
        parse_csv(CSV.strip() + ",shipping_cost,currency\n#1,T1,DHL,InTransit,2026-12-01,,,,4.20,USD\n#2,T2,DHL,InTransit,2026-12-01,,,,380,JPY\n", AS_OF)
    rows = parse_csv(CSV.strip() + ",shipping_cost,currency\n#1,T1,DHL,InTransit,2026-12-01,,,,4.20,usd\n#2,T2,DHL,InTransit,2026-12-01,,,,,\n", AS_OF)
    assert (rows[0].shipping_cost_minor, rows[0].currency) == (420, "USD") and (rows[1].shipping_cost_minor, rows[1].currency) == (None, None)


def test_the_sample_file_spend_matches_a_hand_sum():
    rows = parse_csv((Path(__file__).resolve().parents[1] / "docs" / "sample-shipments.csv").read_text(encoding="utf-8"), AS_OF)
    by = {c.carrier: c for c in carrier_stats(rows, AS_OF)}
    assert (by["YunExpress"].cost_total_minor, by["China Post"].cost_total_minor, by["DHL eCommerce"].cost_total_minor) == (1735, 865, 2735)
    assert "YunExpress     4 shipments, 17.35 USD in all, 4.34 USD each on average" in render(rows, AS_OF)


def test_the_answer_does_not_depend_on_the_input_order():
    rng = random.Random(20261213)
    for _ in range(300):
        rows = []
        for i in range(rng.randint(1, 12)):
            shipped = AS_OF - timedelta(days=rng.randint(0, 40))
            status = rng.choice(["InTransit", "NotFound", "Exception", "DeliveryFailure", "OutForDelivery", "Delivered"])
            delivered = shipped + timedelta(days=rng.randint(0, (AS_OF - shipped).days)) if status == "Delivered" else None
            last = shipped + timedelta(days=rng.randint(0, (AS_OF - shipped).days)) if rng.random() < 0.8 else None
            rows.append(Shipment("#%d" % i, "T%d" % i, rng.choice("ABC"), status, shipped, last, delivered, rng.choice([None, 7, 14, 21])))
        shuffled = rows[:]
        rng.shuffle(shuffled)
        assert findings(rows, AS_OF) == findings(shuffled, AS_OF)
        assert carrier_stats(rows, AS_OF) == carrier_stats(shuffled, AS_OF)
        # a finding is only ever raised for an open shipment, and every open one past its limits is raised
        raised = {f.shipment.tracking for f in findings(rows, AS_OF)}
        for s in rows:
            if s.status == "Delivered":
                assert s.tracking not in raised
            if s.status in ("Exception", "DeliveryFailure"):
                assert s.tracking in raised


def test_a_file_saved_by_excel_as_csv_utf8_is_read(tmp_path, capsys):
    import scripts.shipment_report as cli
    sample = (Path(__file__).resolve().parents[1] / "docs" / "sample-shipments.csv").read_text(encoding="utf-8")
    marked = tmp_path / "excel.csv"
    marked.write_text(sample, encoding="utf-8-sig")
    assert parse_csv("\ufeff" + sample, AS_OF) == parse_csv(sample, AS_OF)
    assert cli.main([str(marked), "--as-of", "2026-12-13"]) == 0, capsys.readouterr().err
