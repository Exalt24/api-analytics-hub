#!/usr/bin/env python
# LIFESPAN: permanent
"""Print the shipments that need chasing and each carrier's transit times from a shipments export.

    python scripts/shipment_report.py docs/sample-shipments.csv --as-of 2026-12-13 [--stuck-days 5] [--missing-days 7] [--late-days 14]

The file is a CSV with order_ref, tracking, carrier, status (17TRACK's words), shipped_on, and optionally last_event_on, delivered_on and promised_days (see docs/inventory-planning.md).
Rules and limits: app/inventory/shipments.py. A row that cannot be read stops the run with its row number.
"""
from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.inventory.shipments import Params, parse_csv, render  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("file")
    ap.add_argument("--as-of", required=True, help="the report date, YYYY-MM-DD")
    ap.add_argument("--stuck-days", type=int, default=Params.stuck_days)
    ap.add_argument("--missing-days", type=int, default=Params.missing_days)
    ap.add_argument("--late-days", type=int, default=Params.late_days)
    args = ap.parse_args(argv)
    try:
        as_of = date.fromisoformat(args.as_of)
        shipments = parse_csv(Path(args.file).read_text(encoding="utf-8-sig"), as_of)
    except (ValueError, OSError) as exc:
        print("cannot read the shipments: %s" % exc, file=sys.stderr)
        return 2
    sys.stdout.write(render(shipments, as_of, Params(args.stuck_days, args.missing_days, args.late_days)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
