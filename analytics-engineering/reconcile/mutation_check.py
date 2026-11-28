#!/usr/bin/env python
"""Break the reconciliation guard one rule at a time, in a private copy, and demand that a test goes red each time.

Each mutant changes one line of reconcile.py (a tolerance widened, a check always true, the exit code forced to zero, a month skipped, a sign flipped, a column swapped);
the copy is run against test_reconcile.py (the made-up figures and the real warehouse with its planted variances). A mutant the tests do not notice means a rule that
could be deleted without anyone knowing. The working tree is not edited.

    python analytics-engineering/reconcile/mutation_check.py
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent

MUTANTS = [
    ("tolerance widened to $1,000", "TOLERANCE_CENTS = 0 ", "TOLERANCE_CENTS = 100000 "),
    ("every difference counted as a match", "    if abs(diff) <= TOLERANCE_CENTS:\n        row.update(status=\"MATCH\"", "    if True:\n        row.update(status=\"MATCH\""),
    ("any refund gap counted as explained", "if expected is not None and abs(diff - expected) <= TOLERANCE_CENTS:", "if expected is not None:"),
    ("net sales timing effect has the wrong sign", "return shift if name == \"refunds\" else -shift", "return shift"),
    ("refund timing worked out the wrong way round", "shift = by_order - by_refund  #", "shift = by_refund - by_order  #"),
    ("timing effect applied to every figure", "    if name not in TIMING_METRICS:\n        return None", "    if False:\n        return None"),
    ("exit code forced to zero", "return 1 if unexplained else 0", "return 0"),
    ("whole period comparison removed", "findings.append(judge(total_r, total_m, \"total\", \"whole period\", name, timing))", "pass"),
    ("last month skipped", "        for period in months:\n            findings.append", "        for period in months[:-1]:\n            findings.append"),
    ("a figure missing on one side no longer unexplained", "if report_v is None or mart_v is None:", "if report_v is None and mart_v is None:"),
    ("over-claim day found on one side only no longer unexplained", "        if r is None or m is None:\n            row.update(status=\"UNEXPLAINED\", why=f\"the {'marts'", "        if r is None and m is None:\n            row.update(status=\"UNEXPLAINED\", why=f\"the {'marts'"),
    ("over-claim timing difference always explained", "            elif abs(diff - expected) <= TOLERANCE_CENTS:\n                row.update(status=\"EXPLAINED\", why=f\"the same refund", "            elif True:\n                row.update(status=\"EXPLAINED\", why=f\"the same refund"),
    ("over-claim amount forgets the store's net sales", "return {d: value_by_day[d] - net_by_day.get(d, 0) for d in value_by_day", "return {d: value_by_day[d] for d in value_by_day"),
    ("plain English says higher for lower", "side = \"higher\" if f[\"difference\"] > 0 else \"lower\"", "side = \"lower\" if f[\"difference\"] > 0 else \"higher\""),
    ("net sales read from gross sales in the marts", "sum(line_net_cents) from {schema}.fct_orders", "sum(line_gross_cents) from {schema}.fct_orders"),
    ("ad spend read from purchase value in the marts", "sum(spend_cents), sum(purchase_value_cents) from {schema}.fct_ad_spend_daily", "sum(purchase_value_cents), sum(purchase_value_cents) from {schema}.fct_ad_spend_daily"),
    ("orders counted as lines", "count(distinct order_id), sum(line_gross_cents)", "count(order_line_id), sum(line_gross_cents)"),
]


def main() -> int:
    src = (HERE / "reconcile.py").read_text(encoding="utf-8")
    work = Path(tempfile.mkdtemp(prefix="ae_rec_mut_"))
    env = dict(os.environ, AE_REPO_ROOT=str(REPO), AE_REQUIRE_SERVICES="1")
    missed = broken = 0
    try:
        def run(text: str, tag: str) -> subprocess.CompletedProcess:
            d = work / tag
            d.mkdir()
            (d / "reconcile.py").write_text(text, encoding="utf-8")
            shutil.copy(HERE / "test_reconcile.py", d / "test_reconcile.py")
            return subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", str(d / "test_reconcile.py")], cwd=d, env=env, capture_output=True, text=True, timeout=300)

        base = run(src, "base")
        print(f"BASELINE {'green' if base.returncode == 0 else 'NOT GREEN'}: {base.stdout.strip().splitlines()[-1] if base.stdout.strip() else base.stderr[-200:]}")
        if base.returncode != 0:
            return 1
        for k, (name, old, new) in enumerate(MUTANTS, 1):
            if src.count(old) != 1:
                print(f"BROKEN MUTANT {name}: the text to replace appears {src.count(old)} times")
                broken += 1
                continue
            p = run(src.replace(old, new), f"m{k}")
            failed = [ln for ln in p.stdout.splitlines() if ln.startswith("FAILED") or " failed" in ln]
            ok = p.returncode != 0
            missed += not ok
            print(f"{'CAUGHT' if ok else 'MISSED'} {name}" + (f": {failed[0][:110]}" if failed else ""), flush=True)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print(f"{len(MUTANTS) - missed - broken} of {len(MUTANTS)} mutants caught")
    return 1 if (missed or broken) else 0


if __name__ == "__main__":
    sys.exit(main())
