# LIFESPAN: permanent (reusable tooling of app/orchestration, see docs/orchestration.md)
"""Read an Azure Cost Management style cost export (CSV), flag spend anomalies and print and save a throttle decision for an agent budget.

    python scripts/spend_throttle.py export.csv --monthly-cap 500000 --out throttle.json

Amounts are minor units (cents): --monthly-cap 500000 is 5,000.00. The exit code is the decision, so a pipeline step can gate on it: 0 allow, 10 cap, 20 pause, 2 for a file it cannot
read. `throttle.json` is what an agent runner reads before it starts work: {"action", "daily_cap", "reasons", "day"}. See docs/orchestration.md; the policy is app/orchestration/spend.py.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.orchestration import spend  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("export")
    parser.add_argument("--monthly-cap", type=int, required=True, help="monthly budget in minor units")
    parser.add_argument("--window", type=int, default=7)
    parser.add_argument("--ratio", type=float, default=2.0)
    parser.add_argument("--floor", type=int, default=500)
    parser.add_argument("--pause-ratio", type=float, default=5.0)
    parser.add_argument("--cap-ratio", type=float, default=1.5)
    parser.add_argument("--out", help="write the decision as JSON here")
    args = parser.parse_args(argv)
    try:
        export = spend.read_export(Path(args.export).read_text(encoding="utf-8-sig"))
    except (OSError, spend.ExportError) as exc:
        print("cannot read the export: %s" % exc, file=sys.stderr)
        return 2
    budget = spend.AgentBudget(args.monthly_cap, args.pause_ratio, args.cap_ratio)
    decision = spend.decide(export.daily, budget, window=args.window, ratio=args.ratio, floor=args.floor)
    flags = spend.detect(export.daily, window=args.window, ratio=args.ratio, floor=args.floor)
    print("%d rows, %d days, currency %s, month to date %d" % (export.rows, len(spend.fill_days(export.daily)), export.currency, decision.month_to_date))
    for line in spend.lines(flags):
        print("anomaly:", line)
    for name, flag in spend.worst_groups(export, decision.day, window=args.window, ratio=args.ratio, floor=args.floor)[:3]:
        print("  from %s: cost %d against baseline %d" % (name, flag.cost, flag.baseline))
    print("decision: %s%s" % (decision.action, "" if decision.daily_cap is None else " (daily cap %d)" % decision.daily_cap))
    for reason in decision.reasons:
        print("  because", reason)
    if args.out:
        Path(args.out).write_text(json.dumps({"action": decision.action, "daily_cap": decision.daily_cap, "reasons": list(decision.reasons), "day": decision.day.isoformat(),
                                              "month_to_date": decision.month_to_date}, indent=2) + "\n", encoding="utf-8")
    return spend.decision_exit_code(decision)


if __name__ == "__main__":
    sys.exit(main())
