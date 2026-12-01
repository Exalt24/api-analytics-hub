# LIFESPAN: permanent (makes the generated cost export that docs/orchestration.md and the spend throttle demo read; no Azure subscription is involved)
"""Write a GENERATED Azure Cost Management style cost details CSV with a quiet month and a planted runaway, for the spend throttle to read.

    python scripts/generate_cost_export.py --out docs/orchestration-sample/cost-export.csv --seed 7 --days 40 --runaway-day 40 --runaway-service "Azure OpenAI"

The columns are the ones in Microsoft's saved cost details page (Date, SubscriptionId, ResourceGroup, ServiceName, MeterCategory, CostInBillingCurrency, BillingCurrency, ChargeType). The figures are
invented: nothing here is from a real subscription.
"""
from __future__ import annotations

import argparse
import random
from datetime import date, timedelta
from pathlib import Path

SERVICES = [("Virtual Machines", "rg-build-agents", 42.0), ("Azure OpenAI", "rg-agents", 18.0), ("Storage", "rg-artifacts", 6.0), ("Azure Monitor", "rg-observability", 4.0)]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--out", required=True)
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--days", type=int, default=40)
    p.add_argument("--start", default="2026-11-01")
    p.add_argument("--runaway-day", type=int, default=0, help="1-based day number on which one service runs away; 0 for none")
    p.add_argument("--runaway-service", default="Azure OpenAI")
    p.add_argument("--runaway-factor", type=float, default=7.0)
    args = p.parse_args(argv)
    rng = random.Random(args.seed)
    start = date.fromisoformat(args.start)
    lines = ["Date,SubscriptionId,ResourceGroup,ServiceName,MeterCategory,CostInBillingCurrency,BillingCurrency,ChargeType"]
    for i in range(args.days):
        day = start + timedelta(days=i)
        for service, group, base in SERVICES:
            cost = base * rng.uniform(0.85, 1.15)
            if args.runaway_day == i + 1 and service == args.runaway_service:
                cost = base * args.runaway_factor
            lines.append("%s,00000000-0000-0000-0000-000000000001,%s,%s,%s,%.4f,USD,Usage" % (day.isoformat(), group, service, service, cost))
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("wrote %d rows to %s" % (len(lines) - 1, args.out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
