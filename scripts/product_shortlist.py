#!/usr/bin/env python
# LIFESPAN: permanent
"""Print the weekly product shortlist from a sheet of candidates.

    python scripts/product_shortlist.py docs/sample-candidates.csv [--min-margin 0.30] [--not-gst-registered]

Columns: product, supplier, supplier_price, shipping, sell_price, and optionally competitor_low and demand_note.
Rules and limits: app/research/shortlist.py. A row that cannot be read stops the run with its row number.
"""
from __future__ import annotations

import argparse
import sys
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.research.shortlist import Terms, render, shortlist  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("file")
    ap.add_argument("--min-margin", type=Decimal, default=Terms.min_margin)
    ap.add_argument("--not-gst-registered", action="store_true")
    args = ap.parse_args(argv)
    terms = Terms(gst_registered=not args.not_gst_registered, min_margin=args.min_margin)
    try:
        results = shortlist(Path(args.file).read_text(encoding="utf-8-sig"), terms)
    except (OSError, ValueError) as exc:
        print(f"cannot read the sheet: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write(render(results))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
