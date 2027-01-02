# LIFESPAN: permanent (the repo's own breakage check for the affiliate commission check, run in CI)
"""Breaks app/affiliate/reconcile.py one hand-made fault at a time and requires tests/test_affiliate.py to go red for each.

THIS EDITS app/affiliate/reconcile.py IN PLACE and writes the original bytes back on exit. Run it in a copy of the repository, never in a tree a sync
might commit, and check `git diff` afterwards.

    python tests/mutation_check_affiliate.py
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "app" / "affiliate" / "reconcile.py"
SUITE = "tests/test_affiliate.py"

# (name, old text, new text)
FAULTS = [
    ("no rounding tolerance", "abs(expected - paid_as) > CENT", "expected != paid_as"),
    ("any commission accepted", "abs(expected - paid_as) > CENT", "False"),
    ("cancelled paid", 'holds.append(("cancelled", "", str(paid_as)))', "pass"),
    ("refund ignored", '"order %s refunds" % order["name"]) > 0:', '"order %s refunds" % order["name"]) > 10**9:'),
    ("pending counted as paid", 'PAID = frozenset({"PAID"})', 'PAID = frozenset({"PAID", "PENDING"})'),
    ("wrong code ignored", 'if _codes(row["Discount codes"]) - on_order:', "if False:"),
    ("self referral case sensitive", '.strip().lower() == affiliate:', '.strip() == affiliate:'),
    ("duplicate accepted", 'if seen[row["Shopify Order ID"]] > 1:', "if False:"),
    ("missing order paid", 'holds.append(("missing order", "", str(paid_as)))', "pass"),
    ("coupon only not listed", 'if row["Conversion Source"].lower() == "coupon-code":', "if False:"),
    ("held sale still paid", "if not holds:", "if True:"),
    ("coupon code case sensitive", "if code.upper() in wanted:", "if code in wanted:"),
    ("cancelled coupon order listed", 'in seen or order.get("cancelledAt"):', "in seen:"),
    ("impossible rate accepted", "if not Decimal(0) < rate <= Decimal(100):", "if False:"),
    ("negative amount accepted", "if not value.is_finite() or value < 0:", "if not value.is_finite():"),
    ("sale without an order id accepted", 'if not row["Shopify Order ID"]:', "if False:"),
    ("input overwritten", "if args.out.resolve() in (args.sales.resolve(), args.orders.resolve()):", "if False:"),
    ("formula left live", 'return "\'" + cell if', "return cell if"),
    ("only the first page read", 'if not page["pageInfo"]["hasNextPage"]:', "if True:"),
    ("graphql error ignored", 'if body.get("errors"):', "if False:"),
]


def run_suite() -> int:
    return subprocess.run([sys.executable, "-B", "-m", "pytest", SUITE, "-q", "-x", "-p", "no:cacheprovider"], cwd=ROOT,
                          capture_output=True, timeout=120).returncode


def check_targets() -> int:
    text = TARGET.read_bytes().decode("utf-8").replace("\r\n", "\n")
    missing = [name for name, old, _ in FAULTS if text.count(old) != 1]
    total = len(FAULTS)
    if missing:
        print("guards whose text is not found exactly once: " + ", ".join(missing))
        return 1
    print("all %d guards find their text; nothing was edited" % total)
    return 0


def main() -> int:
    if sys.argv[1:] == ["--check-targets"]:
        return check_targets()
    if sys.argv[1:]:
        print("the only option is --check-targets; with none, the real source is edited and restored")
        return 2
    original = TARGET.read_bytes()
    text = original.decode("utf-8").replace("\r\n", "\n")
    missing = [name for name, old, _ in FAULTS if text.count(old) != 1]
    if missing:
        print("faults whose text was not found exactly once:", missing)
        return 2
    if run_suite() != 0:
        print("the tests do not pass before any fault is made")
        return 2
    survived = []
    try:
        for name, old, new in FAULTS:
            TARGET.write_bytes(text.replace(old, new).encode("utf-8"))
            caught = run_suite() == 1
            print("%s  %s" % ("caught  " if caught else "SURVIVED", name))
            if not caught:
                survived.append(name)
    finally:
        TARGET.write_bytes(original)
    print("%d of %d faults caught" % (len(FAULTS) - len(survived), len(FAULTS)))
    return 1 if survived else 0


if __name__ == "__main__":
    import mutation_tree
    sys.exit(mutation_tree.run(main, __file__))
