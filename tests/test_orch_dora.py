"""DORA numbers from a run history: hand-made cases with known answers, then seeded random histories checked against the rules."""
from __future__ import annotations

import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.orchestration.dora import compute, parse_commit_times  # noqa: E402

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)


def iso(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


def run(hours_ago: float, conclusion: str | None, sha: str = "a", status: str = "completed") -> dict:
    return {"status": status, "conclusion": conclusion, "headSha": sha, "updatedAt": iso(NOW - timedelta(hours=hours_ago))}


def test_known_history_gives_the_hand_computed_numbers():
    runs = [run(100, "success", "c1"), run(50, "failure", "c2"), run(46, "success", "c3"), run(10, "success", "c4")]
    commits = {
        "c1": iso(NOW - timedelta(hours=104)),  # 4 h from commit to deploy
        "c3": iso(NOW - timedelta(hours=52)),   # 6 h
        "c4": iso(NOW - timedelta(hours=12)),   # 2 h
    }
    m = compute(runs, commits, NOW, days=10)
    assert m["deployments"] == 3
    assert m["deployment_frequency_per_day"] == 0.3
    assert m["lead_time_median_seconds"] == 4 * 3600
    assert m["lead_time_runs_measured"] == 3
    assert m["failed_deployments"] == 1
    assert m["change_failure_rate"] == 0.25
    assert m["time_to_restore_median_seconds"] == 4 * 3600  # failed at 50 h ago, fixed at 46 h ago
    assert m["failures_still_open"] == 0


def test_nothing_to_measure_is_none_never_zero():
    m = compute([], {}, NOW)
    assert m["deployments"] == 0
    assert m["deployment_frequency_per_day"] == 0.0
    assert m["lead_time_median_seconds"] is None
    assert m["change_failure_rate"] is None
    assert m["time_to_restore_median_seconds"] is None


def test_a_failure_with_no_later_success_is_open_not_zero():
    m = compute([run(5, "failure")], {}, NOW)
    assert m["failures_still_open"] == 1
    assert m["time_to_restore_median_seconds"] is None
    assert m["change_failure_rate"] == 1.0


def test_running_queued_cancelled_and_skipped_runs_do_not_count():
    runs = [run(5, None, status="in_progress"), run(5, None, status="queued"), run(4, "cancelled"), run(3, "skipped")]
    m = compute(runs, {}, NOW)
    assert m["deployments"] == 0 and m["failed_deployments"] == 0 and m["change_failure_rate"] is None


def test_the_window_is_respected_at_both_ends():
    inside = run(24 * 9, "success")
    outside = run(24 * 11, "success")
    future = run(-1, "success")  # ended after `now`
    m = compute([inside, outside, future], {}, NOW, days=10)
    assert m["deployments"] == 1


def test_a_timed_out_run_is_a_failed_deploy():
    assert compute([run(3, "timed_out")], {}, NOW)["failed_deployments"] == 1


def test_an_unknown_commit_leaves_only_the_lead_time_number_out():
    m = compute([run(3, "success", "missing")], {}, NOW)
    assert m["deployments"] == 1 and m["lead_time_median_seconds"] is None and m["lead_time_runs_measured"] == 0


def test_commit_times_parse():
    out = parse_commit_times("abc\t2026-12-01T10:00:00+00:00\n\nbad line\ndef\t2026-12-02T11:00:00+00:00\n")
    assert out == {"abc": "2026-12-01T10:00:00+00:00", "def": "2026-12-02T11:00:00+00:00"}


def test_seeded_random_histories_obey_the_rules():
    for seed in range(60):
        rng = random.Random(seed)
        days = rng.choice([7, 14, 30])
        runs, commits, expect_ok, expect_bad = [], {}, 0, 0
        for i in range(rng.randint(0, 40)):
            hours = rng.uniform(-5, 24 * (days + 5))
            kind = rng.choice(["success", "success", "failure", "timed_out", "cancelled", "skipped", None])
            status = "completed" if kind else rng.choice(["in_progress", "queued"])
            sha = "s%d" % i
            r = run(hours, kind, sha, status)
            runs.append(r)
            if rng.random() < 0.8:
                commits[sha] = iso(NOW - timedelta(hours=hours + rng.uniform(0.1, 72)))
            in_window = 0 <= hours < 24 * days
            if status == "completed" and in_window and kind == "success":
                expect_ok += 1
            if status == "completed" and in_window and kind in ("failure", "timed_out"):
                expect_bad += 1
        rng.shuffle(runs)
        m = compute(runs, commits, NOW, days)
        assert m["deployments"] == expect_ok, seed
        assert m["failed_deployments"] == expect_bad, seed
        if expect_ok + expect_bad:
            assert m["change_failure_rate"] == expect_bad / (expect_ok + expect_bad), seed
            assert 0.0 <= m["change_failure_rate"] <= 1.0
        else:
            assert m["change_failure_rate"] is None
        if m["lead_time_median_seconds"] is not None:
            assert m["lead_time_median_seconds"] > 0, seed
        if m["time_to_restore_median_seconds"] is not None:
            assert m["time_to_restore_median_seconds"] > 0, seed
        assert m["failures_still_open"] <= expect_bad
