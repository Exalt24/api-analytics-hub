# LIFESPAN: permanent (the repo's own breakage check for the Xero connector, run in CI)
"""Breaks app/connectors/xero.py one hand-made fault at a time and requires tests/test_xero_connector.py to go red for each.

THIS EDITS app/connectors/xero.py IN PLACE and writes the original bytes back on exit. Run it in a copy of the repository, never in a tree a sync
might commit, and check `git diff` afterwards.

    python tests/mutation_check_xero.py --check-targets      only confirm every fault finds its text
    python tests/mutation_check_xero.py                      every fault
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "app" / "connectors" / "xero.py"
SUITE = "tests/test_xero_connector.py"

# (name, old text, new text)
FAULTS = [
    ("window end included", "AND Date<DateTime(%d", "AND Date<=DateTime(%d"),
    ("drafts counted", '"Statuses": "AUTHORISED,PAID"', '"Statuses": "AUTHORISED,PAID,DRAFT"'),
    ("bills counted as sales", '"where": \'Type=="ACCREC" AND \' + ', '"where": '),
    ("only the first page read", "if page >= count:", "if page >= 1:"),
    ("duplicate row accepted", "if ident in seen:", "if False:"),
    ("currencies added together", "row = money.setdefault((day, currency), [0, 0])", 'row = money.setdefault((day, "NZD"), [0, 0])'),
    ("total used as open balance", 'invoice.get("AmountDue")', 'invoice.get("Total")'),
    ("invoice outside the window accepted", 'raise UpstreamBroken("%s is dated %s, outside the window" % (ident, day))', "pass"),
    ("item outside the window accepted", 'raise UpstreamBroken("%s is dated %s, outside the window" % (what, day))', "pass"),
    ("string false read as reconciled", 'if value is True or value == "true":', "if value:"),
    ("unknown flag read as reconciled", 'raise UpstreamBroken("%s has no readable %s" % (what, name))', "return True"),
    ("reconciled items reported", '            if _flag(row, "IsReconciled", what):\n', '            if _flag(row, "IsReconciled", what) and False:\n'),
    ("deleted bank transaction reported", '                if row.get("Status") == "DELETED":\n                    continue\n                kind', '                kind'),
    ("deleted payment reported", '                if row.get("Status") == "DELETED":\n                    continue\n                # A payment', '                # A payment'),
    ("unlisted account dropped silently", 'raise UpstreamBroken("bank transaction %s is on an account the bank account list does not hold" % ident)', "continue"),
    ("spend read as money in", '"out" if kind.startswith("SPEND") else "in"', '"in"'),
    ("supplier payment read as money in", '"ACCPAYPAYMENT": "out"', '"ACCPAYPAYMENT": "in"'),
    ("customer refund read as money in", '"ARCREDITPAYMENT": "out"', '"ARCREDITPAYMENT": "in"'),
    ("invoice currency amount used", 'row.get("BankAmount")', 'row.get("Amount")'),
    ("missing document never flagged", 'missing = not _flag(row, "HasAttachments", "bank transaction " + ident)', "missing = False"),
    ("payments not read", 'self._paged("Payments", "PaymentID", params)', 'self._paged("Payments", "PaymentID", {"where": "Type==\\"none\\""})'),
    ("tenant header dropped", '"xero-tenant-id": self.tenant_id, ', ""),
    ("XML asked for", '"Accept": "application/json"}', '"Accept": "application/xml"}'),
    ("forbidden read as expired", 'raise AuthRevoked(', 'raise AuthExpired('),
    ("rate limit not retried", "if http == 429:", "if http == 999:"),
    ("outage not retried", "if http >= 500:", "if http >= 600:"),
    ("all accounts listed", """{"where": 'Type=="BANK"'}""", "{}"),
]


def run_suite() -> int:
    return subprocess.run([sys.executable, "-B", "-m", "pytest", SUITE, "-q", "-x", "-p", "no:cacheprovider"], cwd=ROOT,
                          capture_output=True, timeout=120).returncode


def main() -> int:
    original = TARGET.read_bytes()
    text = original.decode("utf-8").replace("\r\n", "\n")
    missing = [name for name, old, _ in FAULTS if text.count(old) != 1]
    if missing:
        print("faults whose text was not found exactly once:", missing)
        return 2
    if "--check-targets" in sys.argv:
        print("every fault found its text")
        return 0
    if run_suite() != 0:
        print("the tests do not pass before any fault is made")
        return 2
    survived = []
    try:
        for name, old, new in FAULTS:
            TARGET.write_bytes(text.replace(old, new).encode("utf-8"))
            # pytest exit 1 is "tests failed"; a collection or syntax error (2 and up) would not show that a test catches anything.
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
