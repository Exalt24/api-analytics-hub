# LIFESPAN: permanent (reusable tooling of app/orchestration, see docs/orchestration.md)
"""Measure the orchestration code and write the numbers a regression gate compares: how fast the spend detector reads a large export, and how stable a failure's fingerprint is under noise.

    python scripts/measure_orchestration.py --out current.json [--simulate-regression]

Metrics (all measured on this machine, so the baseline carries a wide tolerance):
  detector_ms_per_100k_rows   wall time to read and analyse a generated 100,000 row cost export (lower is better)
  fingerprint_stability_pct   of 400 noisy variants of 4 different failure logs, the percentage that map to the fingerprint of their own failure (higher is better)
  distinct_failures_found     how many different fingerprints the 4 failures produced (must stay 4)

`--simulate-regression` degrades the numbers on purpose (it slows the detector run down and merges two failures' error lines into one log) so the pipeline's failure path can be shown on demand.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import time
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.orchestration import spend  # noqa: E402
from app.orchestration.failure_ticket import FailureReport, fingerprint  # noqa: E402

LOGS = [
    "{t} collected {n} items\n{t} FAILED tests/test_a.py::test_one - AssertionError: expected 3 got {n}\n{t} Error: Process completed with exit code 1.",
    "{t} Deploying build {n}\n{t} ERROR connection timeout after {n} ms to 10.0.0.{n}\nTimeoutError",
    "lint run {n}\nfatal: ruff found {n} problems in src/{n}.py",
    "{t} migrating schema\n{t} Exception: relation \"orders\" already exists (run {n})",
]


def noisy(template: str, rng: random.Random) -> str:
    return template.format(t="2026-12-01T%02d:%02d:%02dZ" % (rng.randint(0, 23), rng.randint(0, 59), rng.randint(0, 59)), n=rng.randint(10, 99999))


def generate_export(rows: int, rng: random.Random) -> str:
    lines = ["Date,SubscriptionId,ResourceGroup,ServiceName,CostInBillingCurrency,BillingCurrency"]
    start = date(2025, 1, 1)
    for i in range(rows):
        day = start + timedelta(days=i % 365)
        lines.append("%s,sub-%d,rg-%d,Service%d,%.2f,USD" % (day.isoformat(), i % 7, i % 11, i % 13, rng.uniform(0.5, 40.0)))
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--out", required=True)
    p.add_argument("--simulate-regression", action="store_true")
    args = p.parse_args(argv)
    rng = random.Random(20261201)
    text = generate_export(100_000, rng)
    started = time.perf_counter()
    export = spend.read_export(text)
    spend.detect(export.daily)
    elapsed_ms = (time.perf_counter() - started) * 1000
    if args.simulate_regression:
        time.sleep(4.0)
        elapsed_ms += 4000
    owners: list[str] = []
    prints = []
    for index, template in enumerate(LOGS):
        base = fingerprint(FailureReport("web-ci", "stage%d" % index, "0", "u", noisy(template, random.Random(index))))
        owners.append(base)
        for _ in range(100):
            log = noisy(template, rng)
            if args.simulate_regression and rng.random() < 0.3:
                log += "\n" + noisy(LOGS[(index + 1) % len(LOGS)], rng)
            prints.append((base, fingerprint(FailureReport("web-ci", "stage%d" % index, "0", "u", log))))
    stable = 100.0 * sum(1 for want, got in prints if want == got) / len(prints)
    result = {"detector_ms_per_100k_rows": round(elapsed_ms, 1), "fingerprint_stability_pct": round(stable, 2), "distinct_failures_found": len(set(owners))}
    Path(args.out).write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
