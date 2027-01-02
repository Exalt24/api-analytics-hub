# LIFESPAN: permanent (the repo's own breakage check for the rent roll check, run in CI)
"""Breaks app/rentroll/reconcile.py one hand-made fault at a time and requires tests/test_rentroll.py to go red for each.

THIS EDITS app/rentroll/reconcile.py IN PLACE and writes the original bytes back on exit. Run it in a copy of the repository, never in a tree a sync
might commit, and check `git diff` afterwards.

    python tests/mutation_check_rentroll.py
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "app" / "rentroll" / "reconcile.py"
SUITE = "tests/test_rentroll.py"

# (name, old text, new text)
FAULTS = [
    ("notice without a lease not listed", 'NEEDS_LISTING = frozenset({"vacant-unrented", "notice-unrented"})', 'NEEDS_LISTING = frozenset({"vacant-unrented"})'),
    ("leased vacancy listed", 'NEEDS_LISTING = frozenset({"vacant-unrented", ', 'NEEDS_LISTING = frozenset({"vacant-rented", "vacant-unrented", '),
    ("known vacancy listed again", "(ours is None or ours.status != theirs.status)", "True"),
    ("credit counted as late", "theirs.past_due > 0 and ", ""),
    ("threshold exclusive", "theirs.past_due >= min_past_due", "theirs.past_due > min_past_due"),
    ("unit missing from export ignored", 'add("mismatch", "unit", "listed", "not in export")', "pass"),
    ("unit missing from sheet ignored", 'add("mismatch", "unit", "not in sheet", "listed")', "pass"),
    ("tenant not compared", "if _words(ours.tenant) != _words(theirs.tenant):", "if False:"),
    ("name order matters", 'return " ".join(sorted(re.findall(r"\\w+", text.lower())))', 'return text.lower()'),
    ("rent not compared", "if ours.rent != theirs.rent and theirs.rent is not None:", "if False:"),
    ("missing rent ignored", 'elif theirs.rent is None and ours.rent is not None and theirs.status in ("Occupied", "Notice"):', "elif False:"),
    ("lease end not compared", "ours.lease_end != theirs.lease_end:", "False:"),
    ("property ignored in the key", 'return " ".join(property_name.lower().split()), ', 'return "", '),
    ("duplicate unit accepted", "if key in units:", "if False:"),
    ("unknown status read as occupied", "status = STATUS_MAP.get(status_text.lower())", 'status = STATUS_MAP.get(status_text.lower(), "Occupied")'),
    ("bad amount read as blank", 'raise Unreadable("%s: %r is not an amount" % (where, text)) from None', "return None"),
    ("NaN accepted", "if not value.is_finite():", "if False:"),
    ("property footer not checked", "elif stated != per_property:", "elif False:"),
    ("total footer not checked", "total_stated is not None and total_stated != len(units)", "False"),
    ("repeated column accepted", "if repeated:", "if False:"),
    ("ambiguous property picked", "if len(found) > 1:", "if len(found) > 9:"),
    ("formula left live", 'return "\'" + cell if', "return cell if"),
    ("input overwritten", "if args.out.resolve() in (args.export.resolve(), args.master.resolve()):", "if False:"),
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
