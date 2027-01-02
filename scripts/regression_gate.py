# LIFESPAN: permanent (reusable tooling of app/orchestration, see docs/orchestration.md)
"""The regression gate as a pipeline step: compare a run's measured numbers with a baseline and fail the step when one has drifted too far.

    python scripts/regression_gate.py --baseline devops/baseline.json --current current.json

Both files are JSON: the baseline `{"metric": {"value": 12.0, "better": "lower", "tolerance_pct": 25}}`, the run `{"metric": 13.1}`. Exit 0 passes, 1 fails (each failure on its own line),
2 when a file cannot be read. A metric the baseline names and the run did not report fails; a metric only the run reports is listed and does not. Rules: app/orchestration/gates.py.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.orchestration.gates import regression_gate  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--baseline", required=True)
    p.add_argument("--current", required=True)
    args = p.parse_args(argv)
    try:
        baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8-sig"))
        current = json.loads(Path(args.current).read_text(encoding="utf-8-sig"))
        if not isinstance(baseline, dict) or not isinstance(current, dict):
            raise ValueError("a file is not a JSON object")
    except (OSError, ValueError) as exc:
        print("cannot read the gate files: %s" % exc, file=sys.stderr)
        return 2
    result = regression_gate(baseline, current)
    for name in sorted(baseline):
        if name in current:
            print("%s: %s (baseline %s)" % (name, current[name], baseline[name].get("value") if isinstance(baseline[name], dict) else "?"))
    for name in result.new_metrics:
        print("new metric, not gated: %s" % name)
    for failure in result.failures:
        print("REGRESSION: %s" % failure)
    print("regression gate: %s" % ("PASS" if result.ok else "FAIL"))
    return 0 if result.ok else 1


if __name__ == "__main__":
    sys.exit(main())
