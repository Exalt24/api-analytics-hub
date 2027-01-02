# LIFESPAN: permanent (the repo's own mutation check for Stripe Connect's events applied to rep payouts)
"""Mutation control for app/billing/payout_events.py and the lines that connect it: what a reversal owes back, which account event wins, and whose event it is.

It follows tests/mutation_check_stripe_connect.py: break one guard at a time and require a test it NAMES to go red. It needs Postgres (ANALYTICS_TEST_DSN, a scratch database)
and stripe-mock on 127.0.0.1:12111.

THIS EDITS THE FILES IN PLACE and writes the original bytes back on a normal exit, Ctrl-C and SIGTERM. Run it in a copy of the repository, never in a tree a sync might commit.

    python tests/mutation_check_payout_events.py --check-targets      only confirm every guard finds its text
    python tests/mutation_check_payout_events.py                      every guard
"""
from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVENTS = "app/billing/payout_events.py"
PAYOUTS = "app/billing/payouts.py"
WEBHOOKS = "app/billing/webhooks.py"
MIGRATION = "migrations/064_payout_events.sql"
SUITE = "tests/test_commission_payouts_db.py"
TIMEOUT_SECONDS = 180


def venv_python() -> Path:
    rel = ("Scripts", "python.exe") if os.name == "nt" else ("bin", "python")
    candidate = ROOT.joinpath(".venv", *rel)
    return candidate if candidate.exists() else Path(sys.executable)


PY = venv_python()

PART = "taken_back_by_stripe_is_owed_again"
EARLY = "reversal_that_beats"
ACCOUNT = "account_event_says_whether"
BANK = "bank_that_refuses"

# (name, file, old text, new text, test-name fragments of which at least one must fail, why it matters)
MUTATIONS = [
    ("money taken back is not owed again", PAYOUTS, "sum(amount_minor - reversed_minor)", "sum(amount_minor)", [PART], "the rep would be shown as paid money that came back"),
    ("a repeat is applied again", EVENTS, '    if back <= row["reversed_minor"]:\n', "    if False:\n", [PART], "a late, smaller total would undo a whole reversal"),
    ("a partial reversal fails the payout", EVENTS, '"failed" if whole else "paid"', '"failed"', [PART], "the whole payout would be owed again after a part came back"),
    ("payout id on the transfer ignored", EVENTS, '        return rows or (', '        return rows or [] and (', [EARLY], "a reversal that beats our note of the transfer id would never route"),
    ("an older account event wins", EVENTS, "and (ready_as_of is null or ready_as_of <= $3) ", "", [ACCOUNT], "a finished rep would be shown as unfinished"),
    ("readiness ignores payouts", EVENTS, 'said.kind == "account_ready"', 'said.kind.startswith("account_")', [ACCOUNT], "a rep who cannot be paid would read as ready"),
    ("bank refusal tells nobody", EVENTS, '    await payments.notify(conn, tenant_id, "rep_payout_problem", str(rep), message)\n', "", [BANK], "nobody would learn the rep's bank refused"),
    ("an older bank event wins", EVENTS, "and (bank_as_of is null or bank_as_of <= $3) ", "", ["until_a_later_payment"], "a paid rep would keep reading as refused"),
    ("a later payment leaves the refusal up", EVENTS, 'await _bank(conn, event.get("account"), None, at)', 'await _bank(conn, "", None, at)', ["until_a_later_payment"], "the listing would say refused for ever"),
    ("the listing does not name the rep", PAYOUTS, "a.bank_problem, u.label as rep", "a.bank_problem, null::text as rep", ["until_a_later_payment"], "whoever pays cannot tell whose row it is"),
    ("event account not passed to the router", WEBHOOKS, ', event.get("account"))\n', ")\n", [BANK], "a payout event could not be routed"),
    ("the settle answer overwrites a reversal", PAYOUTS, "case when reversed_minor >= amount_minor then 'failed' else $2 end", "$2", ["lands_while_the_transfer"], "the label would go back to paid"),
    ("router cannot read payouts", MIGRATION, "grant select (id, tenant_id, rep_user_id, transfer_id) on commission_payout to billing_router;\n", "", [PART, EARLY], "no reversal could be routed"),
]


def run_suite() -> tuple[int, str]:
    proc = subprocess.run([str(PY), "-m", "pytest", SUITE, "-q", "-p", "no:cacheprovider", "--no-header"], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=TIMEOUT_SECONDS, env={**os.environ, "STRIPE_MOCK_REQUIRE": "1", "BILLING_REQUIRE_DB": "1"})
    return proc.returncode, proc.stdout + proc.stderr


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check-targets", action="store_true")
    args = ap.parse_args()
    originals = {rel: (ROOT / rel).read_bytes() for rel in {m[1] for m in MUTATIONS}}
    texts = {rel: raw.decode("utf-8").replace("\r\n", "\n") for rel, raw in originals.items()}

    def restore(*_a):
        for rel, raw in originals.items():
            (ROOT / rel).write_bytes(raw)
        if _a:
            sys.exit(130)

    signal.signal(signal.SIGINT, restore)
    signal.signal(signal.SIGTERM, restore)
    missing = [name for name, rel, old, *_ in MUTATIONS if texts[rel].count(old) != 1]
    if missing:
        print("guards whose text was not found exactly once:", missing)
        return 2
    if args.check_targets:
        print("every guard found its text")
        return 0
    code, out = run_suite()
    if code != 0:
        print("baseline is not green:\n" + out[-1500:])
        return 2
    survived = []
    try:
        for name, rel, old, new, fragments, why in MUTATIONS:
            (ROOT / rel).write_text(texts[rel].replace(old, new), encoding="utf-8")
            code, out = run_suite()
            (ROOT / rel).write_bytes(originals[rel])
            failed_names = [line for line in out.splitlines() if line.startswith("FAILED")]
            named = any(any(f in line for f in fragments) for line in failed_names)
            status = "KILLED" if code != 0 and named else ("RED BUT NOT BY A NAMED TEST" if code != 0 else "SURVIVED")
            print("%-48s %s" % (name, status), flush=True)
            if status != "KILLED":
                survived.append((name, why))
    finally:
        restore()
    print("%d of %d mutants killed by a named test" % (len(MUTATIONS) - len(survived), len(MUTATIONS)))
    for name, why in survived:
        print("NOT KILLED: %s (%s)" % (name, why))
    return 1 if survived else 0


if __name__ == "__main__":
    import mutation_tree
    sys.exit(mutation_tree.run(main, __file__))
