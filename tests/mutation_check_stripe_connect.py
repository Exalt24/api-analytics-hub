# LIFESPAN: permanent (the repo's own mutation check for the Stripe Connect module, run by hand and in the saved output)
"""Mutation control for app/billing/stripe_connect.py: the fee split, the destination charge, the account header on a payout, the idempotency and amount guards and the event kinds.

It follows tests/mutation_check_stripe_webhooks.py: break one guard at a time and require a test it NAMES to go red. It needs stripe-mock running on 127.0.0.1:12111
(docker run --rm -d -p 12111:12111 stripe/stripe-mock:v0.206.0) and no database.

THIS EDITS app/billing/stripe_connect.py IN PLACE and writes the original bytes back on a normal exit, Ctrl-C and SIGTERM. Run it in a copy of the repository, never in a tree a
sync might commit, and check `git diff` afterwards.

    python tests/mutation_check_stripe_connect.py --check-targets      only confirm every guard finds its text
    python tests/mutation_check_stripe_connect.py                      every guard
"""
from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "app" / "billing" / "stripe_connect.py"
SUITE = "tests/test_billing_stripe_connect.py"
TIMEOUT_SECONDS = 120


def venv_python() -> Path:
    rel = ("Scripts", "python.exe") if os.name == "nt" else ("bin", "python")
    candidate = ROOT.joinpath(".venv", *rel)
    return candidate if candidate.exists() else Path(sys.executable)


PY = venv_python()

# (name, old text, new text, test-name fragments of which at least one must fail, why it matters)
MUTATIONS = [
    ("fee rounds up", "    fee = amount_minor * fee_bp // 10000\n", "    fee = -(-amount_minor * fee_bp // 10000)\n",
     ["split_rounds_the_fee_down", "never_loses_or_invents"], "the platform would take more than its percentage"),
    ("fee rate above 100 percent allowed", "not 0 <= fee_bp <= 10000", "not 0 <= fee_bp <= 20000",
     ["refuses_what_is_not_a_positive_integer"], "a provider could be charged more than the payment"),
    ("zero amount allowed", "amount_minor <= 0:\n        raise ValueError(\"an amount is a positive integer", "amount_minor < 0:\n        raise ValueError(\"an amount is a positive integer",
     ["refuses_what_is_not_a_positive_integer", "without_a_usable_idempotency_key_or_amount"], "a zero transfer would be sent"),
    ("application fee not sent", "        if fee:\n            params[\"application_fee_amount\"] = fee\n", "",
     ["destination_charge_carries_the_fee", "requests_sent_have_the_fee"], "the platform would earn nothing on a booking"),
    ("destination not sent", '"transfer_data": {"destination": destination}', '"transfer_data": {}',
     ["destination_charge_carries_the_fee", "requests_sent_have_the_fee"], "the provider would never be paid"),
    ("payout without the connected account header", ', "stripe_account": account_id}', "}",
     ["requests_sent_have_the_fee", "payout_runs_as_the_connected_account"], "the payout would come out of the platform's own balance"),
    ("idempotency key length unchecked", "    if not 0 < len(idempotency_key) <= 255:\n", "    if False:\n",
     ["without_a_usable_idempotency_key_or_amount"], "a retry could pay a provider twice"),
    ("account ready without payouts", 'bool(obj.get("charges_enabled")) and bool(obj.get("payouts_enabled"))', 'bool(obj.get("charges_enabled"))',
     ["ready_only_when_charges_and_payouts"], "a provider would be offered work before they can be paid"),
    ("payout failure code dropped", 'obj.get("failure_code") or "unknown"', 'obj.get("failure_code")',
     ["each_connect_event_becomes"], "support would not see why the bank refused"),
    ("transfer reversal uses the full amount", 'obj.get("amount_reversed", obj.get("amount", 0))', 'obj.get("amount", obj.get("amount_reversed", 0))',
     ["each_connect_event_becomes"], "a partial reversal would be booked as a full one"),
]


def run_suite() -> tuple[int, str]:
    proc = subprocess.run([str(PY), "-m", "pytest", SUITE, "-q", "-p", "no:cacheprovider", "-x", "--no-header"], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT_SECONDS,
                          env={**os.environ, "STRIPE_MOCK_REQUIRE": "1"})
    return proc.returncode, proc.stdout + proc.stderr


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check-targets", action="store_true")
    args = ap.parse_args()
    original = TARGET.read_bytes()
    text = original.decode("utf-8")

    def restore(*_a):
        TARGET.write_bytes(original)
        if _a:
            sys.exit(130)

    signal.signal(signal.SIGINT, restore)
    signal.signal(signal.SIGTERM, restore)
    missing = [name for name, old, *_ in MUTATIONS if text.count(old) != 1]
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
        for name, old, new, fragments, why in MUTATIONS:
            TARGET.write_text(text.replace(old, new), encoding="utf-8")
            code, out = run_suite()
            failed_names = [line for line in out.splitlines() if line.startswith("FAILED")]
            named = any(any(f in line for f in fragments) for line in failed_names)
            status = "KILLED" if code != 0 and named else ("RED BUT NOT BY A NAMED TEST" if code != 0 else "SURVIVED")
            print("%-48s %s" % (name, status))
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
