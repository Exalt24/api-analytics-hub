"""Tests for the NLQ harness. The statistics and the comparison need nothing running; the oracle test needs the warehouse and Cube.

    python -m pytest analytics-engineering/nlq/test_harness.py -q        (AE_REQUIRE_SERVICES=1 makes a missing service fail instead of skip)
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import harness  # noqa: E402
from questions import QUESTIONS  # noqa: E402

REQUIRE = os.environ.get("AE_REQUIRE_SERVICES") == "1"


def test_wilson_interval_known_values():
    lo, hi = harness.wilson(0, 10)
    assert lo == 0.0 and 0.25 < hi < 0.32
    lo, hi = harness.wilson(50, 100)
    assert abs(lo - 0.404) < 0.002 and abs(hi - 0.596) < 0.002
    assert harness.wilson(0, 0) == (0.0, 1.0)


def test_cluster_bootstrap_is_wider_when_questions_differ():
    even = {f"q{i}": [True, False, True] for i in range(20)}
    split = {f"q{i}": ([True] * 3 if i % 3 else [False] * 3) for i in range(20)}
    w_even = harness.cluster_bootstrap(even)
    w_split = harness.cluster_bootstrap(split)
    assert (w_split[1] - w_split[0]) > (w_even[1] - w_even[0])
    assert harness.cluster_bootstrap({"a": [True], "b": [True]}) == (1.0, 1.0)


def q(shape):
    return {"shape": shape}


def test_scalar_comparison():
    ans = {"query": {"measures": ["m"]}, "data": [{"m": "100.004"}]}
    assert harness.compare(q("scalar"), [(100.0,)], ans)[0] == "correct"
    assert harness.compare(q("scalar"), [(101.0,)], ans)[0] == "wrong_value"
    two = {"query": {"measures": ["m"]}, "data": [{"m": "1", "d": "a"}, {"m": "2", "d": "b"}]}
    assert harness.compare(q("scalar"), [(3.0,)], two)[0] == "wrong_shape", "a split into groups is not a single number even when it adds up"
    assert harness.compare(q("scalar"), [(1.0,)], {"query": {"measures": ["m"]}, "data": []})[0] == "wrong_shape"


def test_grouped_comparison_month_labels_and_identifier_columns():
    rows = [("2026-05", 10.0), ("2026-06", 20.0)]
    iso = {"query": {"measures": ["m"]}, "data": [{"o.d": "2026-05-01T00:00:00.000", "o.d.month": "2026-05-01T00:00:00.000", "m": "10"},
                                                   {"o.d": "2026-06-01T00:00:00.000", "o.d.month": "2026-06-01T00:00:00.000", "m": "20"}]}
    assert harness.compare(q("grouped"), rows, iso)[0] == "correct"
    names = {"query": {"measures": ["m"]}, "data": [{"x.month": "June", "m": "20"}, {"x.month": "May", "m": "10"}]}
    assert harness.compare(q("grouped"), rows, names)[0] == "correct"
    wrong = {"query": {"measures": ["m"]}, "data": [{"x.month": "June", "m": "21"}, {"x.month": "May", "m": "10"}]}
    assert harness.compare(q("grouped"), rows, wrong)[0] == "wrong_value"
    missing = {"query": {"measures": ["m"]}, "data": [{"x.month": "May", "m": "10"}]}
    assert harness.compare(q("grouped"), rows, missing)[0] == "wrong_shape"
    ids = {"query": {"measures": ["m"]}, "data": [{"c.id": "cmp_a", "c.name": "A", "m": "1"}, {"c.id": "cmp_b", "c.name": "B", "m": "2"}]}
    assert harness.compare(q("grouped"), [("A", 1.0), ("B", 2.0)], ids)[0] == "correct"


def test_top1_comparison():
    ans = {"query": {"measures": ["m"]}, "data": [{"c.id": "cmp_a", "c.name": "A", "m": "9"}, {"c.id": "cmp_b", "c.name": "B", "m": "2"}]}
    assert harness.compare(q("top1"), [("A",)], ans)[0] == "correct"
    assert harness.compare(q("top1"), [("B",)], ans)[0] == "wrong_value"


def test_unusable_output_is_counted_apart_from_a_wrong_number():
    question = QUESTIONS[0]
    assert harness.run_trial(question, "I think it is about 7000 orders")["status"] == "bad_output"
    assert harness.run_trial(question, '{"dimensions": ["orders.channel"]}')["status"] == "bad_output"


def test_every_question_has_its_parts():
    ids = [x["id"] for x in QUESTIONS]
    assert len(ids) == len(set(ids)) >= 30
    for x in QUESTIONS:
        assert x["shape"] in ("scalar", "grouped", "top1") and x["oracle"]["measures"] and x["sql"].lstrip().lower().startswith("select")
        assert x["oracle"]["measures"][0] == x["measure"]


def test_the_report_keeps_every_failed_trial():
    rows = [{"id": "orders_total", "question": "q", "status": "correct", "trial": 1, "model": "m"},
            {"id": "orders_total", "question": "q", "status": "wrong_value", "trial": 2, "model": "m", "query": {"measures": ["orders.order_lines"]}, "got": 1, "expected": 2, "diagnosis": "measure"},
            {"id": "gross_total", "question": "q2", "status": "bad_output", "trial": 1, "model": "m", "query": None, "got": None, "expected": None, "diagnosis": "x"}]
    text = harness.build_report(rows)
    assert "Accuracy: 1 of 3 trials = 33.3%" in text
    assert "Failed trials (2), all kept" in text and "orders.order_lines" in text and "bad_output" in text


def test_oracle_scores_every_question():
    """The key (expected SQL on the raw tables), the Cube model and the comparison agree: a perfect model gets all of them right."""
    try:
        harness.cube_get("meta")
        harness.expected_rows("select 1")
    except Exception as exc:  # noqa: BLE001
        if REQUIRE:
            raise
        pytest.skip(f"services not reachable: {exc}")
    bad = [(x["id"], r["status"], r.get("got"), r.get("expected")) for x in QUESTIONS for r in [harness.run_trial(x, None, oracle=True)] if r["status"] != "correct"]
    assert not bad, bad
