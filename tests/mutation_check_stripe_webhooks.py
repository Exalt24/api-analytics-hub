# LIFESPAN: permanent (the repo's own mutation check for the Stripe webhook receiver's disputes, dead letters and audit trail, run by hand and in the saved output)
"""Mutation control for the dispute handling, the dead letter state and the audit trail of the Stripe webhook receiver.

It follows tests/mutation_check_sms.py: break one guard at a time and require a test it NAMES to go red, so a guard is not "covered" by an unrelated test that happens
to break. It needs Postgres (ANALYTICS_TEST_DSN, default the compose one on 5433, a scratch database: the suites drop and recreate the public schema) and runs
tests/test_billing_disputes_db.py and tests/test_billing_webhooks_db.py.

THIS EDITS app/billing/*.py AND migrations/028_billing_disputes.sql IN PLACE. It writes each mutation into the real file, runs the tests, and writes the original bytes
back. Run it in a COPY of the repository, never in a tree a sync might commit: a killed process can leave a weakened guard in the source, and `git diff` is how to check.
A normal exit, Ctrl-C and SIGTERM all restore the files first.

    python tests/mutation_check_stripe_webhooks.py --check-targets      only confirm every guard finds its text
    python tests/mutation_check_stripe_webhooks.py --match signature    only the guards whose name holds a word
    python tests/mutation_check_stripe_webhooks.py                      every guard

An argument it does not know is refused with exit 2, and nothing is edited.
"""
from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEBHOOKS = ROOT / "app" / "billing" / "webhooks.py"
DISPUTES = ROOT / "app" / "billing" / "disputes.py"
PAYMENTS = ROOT / "app" / "billing" / "payments.py"
MIGRATION = ROOT / "migrations" / "028_billing_disputes.sql"
SUITES = ["tests/test_billing_disputes_db.py", "tests/test_billing_webhooks_db.py"]
BASELINE_TIMEOUT_SECONDS = 300
MUTANT_TIMEOUT_SECONDS = 240


def venv_python() -> Path:
    rel = ("Scripts", "python.exe") if os.name == "nt" else ("bin", "python")
    candidate = ROOT.joinpath(".venv", *rel)
    return candidate if candidate.exists() else Path(sys.executable)


PY = venv_python()

# (name, file, old text, new text, test-name fragments of which at least one must fail, why it matters)
MUTATIONS = [
    # -- the four defects the receiver must never have
    ("skipped signature check", WEBHOOKS,
     "    verify(payload, header, secrets, now=time.time() if now is None else now, tolerance=tolerance)\n", "    pass\n",
     ["tampered_stale_or_wrongly_signed"], "a forged dispute would be applied"),
    ("replayed event id applied twice", WEBHOOKS,
     'if seen["status"] != "held":', "if False:",
     ["replayed_event_id", "ten_concurrent"], "Stripe retries and the same dispute would hold the credit again"),
    ("second event object for one dispute applied again", DISPUTES,
     '    if recorded is not None:\n', '    if False:\n',
     ["replayed_event_id"], "Stripe can send two event objects for one dispute"),
    ("dispute applied before its payment was credited", DISPUTES,
     '    if pay["purpose"] == "topup" and amount > pay["credited_minor"]:\n        return "held", "the dispute is for %d and only %d of the payment is credited so far" % (amount, pay["credited_minor"])\n',
     "",
     ["beats_its_payment"], "a dispute that arrives first would hold credit that is not there yet"),
    ("refund applied before its payment", PAYMENTS,
     (('if row is None or row["status"] != "succeeded":\n        return "held", "the refund arrived before', 'if row is None:\n        return "held", "the refund arrived before'),
      ('    if total > row["credited_minor"]:\n        return "held", "refunded total', '    if False:\n        return "held", "refunded total'),
      ('    if not outcome.ok:\n        said = ', '    if False:\n        said = ')),
     None,
     ["refund_that_beats_its_payment"], "a refund that arrives first would reverse credit that is not there yet"),
    ("fault between claim and apply is absorbed", WEBHOOKS,
     '    except (payments.PaymentMismatch, NoSubscription, UnknownPlan) as exc:\n        return "held", str(exc)[:300]\n',
     '    except (payments.PaymentMismatch, NoSubscription, UnknownPlan) as exc:\n        return "held", str(exc)[:300]\n    except RuntimeError:\n        return "processed", "absorbed"\n',
     ["fault_after_the_claim"], "the claim would be marked processed with no dispute behind it, so the retry is told duplicate and the dispute is lost"),
    # -- the money of a dispute
    ("hold ignores what the wallet holds", DISPUTES, "held = min(amount, available)", "held = amount",
     ["already_spent"], "the wallet would be pushed below zero"),
    ("winning gives nothing back", DISPUTES, 'if held > 0 and outcome in ("won", "lost"):', 'if held > 0 and outcome == "lost":',
     ["dispute_holds_the_credit"], "the customer would lose credit for a dispute we won"),
    ("losing gives the credit back", DISPUTES, 'other = Line("wallet", -held) if outcome == "won" else Line("provider_clearing", -held)', 'other = Line("wallet", -held)',
     ["lost_dispute"], "the money Stripe took would be returned to the customer"),
    ("warning inquiry moves money", DISPUTES, 'if not status.startswith("warning") and pay["purpose"] == "topup":', 'if pay["purpose"] == "topup":',
     ["warning_inquiry"], "an inquiry moves no funds at Stripe"),
    ("an inquiry that became a chargeback takes nothing", DISPUTES, 'if row["outcome"] is not None or not row["status"].startswith("warning") or status.startswith("warning"):', "if True:",
     ["becomes_a_chargeback"], "the customer would keep credit the provider took back"),
    ("closed before created is ignored", DISPUTES, 'return "held", "dispute %s closed before its opening was recorded" % dispute_id', 'return "ignored", "dispute %s closed before its opening was recorded" % dispute_id',
     ["closed_that_beats_its_created"], "the closing would be lost for good"),
    ("held events not retried when a dispute opens", WEBHOOKS, '"invoice.paid", "charge.dispute.created", "charge.refunded", "checkout.session.completed"', '"invoice.paid", "charge.refunded", "checkout.session.completed"',
     ["closed_that_beats_its_created"], "a closing that waited would wait for ever"),
    ("closed twice applied twice", DISPUTES, 'if row["outcome"] is not None:\n        return "ignored"', 'if False:\n        return "ignored"',
     ["second_closed_event_object"], "a repeated closing would release or write off the same credit twice"),
    # -- dead letters and the audit trail
    ("tries are not counted", WEBHOOKS, 'attempts = int(row["attempts"]) + (1 if count_attempt else 0)', 'attempts = int(row["attempts"])',
     ["five_tries"], "an event that can never apply would be retried for ever"),
    ("malformed event held instead of dead", WEBHOOKS, 'return "dead", ("malformed %s: %s"', 'return "held", ("malformed %s: %s"',
     ["malformed_dispute"], "a body that is missing a field can never apply by trying again"),
    ("no notice for a dead event", WEBHOOKS, 'if status == "dead":\n        await payments.notify', 'if False:\n        await payments.notify',
     ["malformed_dispute"], "nobody would hear that an event was set aside"),
    ("requeue keeps the old attempts", WEBHOOKS, "set status = 'held', detail = 'requeued', attempts = 0", "set status = 'held', detail = 'requeued'",
     ["five_tries"], "a requeued event would die again on its first try"),
    ("no audit row", WEBHOOKS, 'if count_attempt or status != "held":', "if False:",
     ["every_attempt", "malformed_dispute"], "an applied event would leave no trace of what happened"),
    ("audit trail can be edited", MIGRATION, "grant select, insert on billing_webhook_audit to app_request;", "grant select, insert, update, delete on billing_webhook_audit to app_request;",
     ["every_attempt"], "the trail would be rewritable by the role that writes it"),
    ("disputes visible to every tenant", MIGRATION,
     "create policy billing_dispute_by_tenant on billing_dispute\n    using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)",
     "create policy billing_dispute_by_tenant on billing_dispute\n    using (true)",
     ["every_attempt"], "one tenant would read another's disputes"),
    ("audit rows visible to every tenant", MIGRATION,
     "create policy billing_webhook_audit_by_tenant on billing_webhook_audit\n    using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)",
     "create policy billing_webhook_audit_by_tenant on billing_webhook_audit\n    using (true)",
     ["every_attempt"], "one tenant would read another's audit trail"),
]


def run_suite(timeout: int = MUTANT_TIMEOUT_SECONDS):
    """(True when green, False when red, None when hung), and the names of the failed tests. A run that skipped tests is red: a mutant must not hide behind a missing database."""
    env = dict(os.environ, BILLING_REQUIRE_DB="1", STRIPE_MOCK_REQUIRE="1")
    env.setdefault("ANALYTICS_TEST_DSN", "postgresql://analytics:analytics@127.0.0.1:5433/analytics")
    env.setdefault("STRIPE_MOCK_URL", "http://127.0.0.1:12543")
    try:
        proc = subprocess.run([str(PY), "-m", "pytest", *SUITES, "-q", "-x", "-p", "no:cacheprovider", "-rfEs"], cwd=ROOT, env=env, capture_output=True, encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, []
    out = proc.stdout + proc.stderr
    failed = [line.split(" ", 1)[1].split(" - ")[0] for line in out.splitlines() if line.startswith(("FAILED ", "ERROR "))]
    skipped = " skipped" in out.splitlines()[-1] if out.strip() else False
    return (proc.returncode == 0 and not skipped), failed


def normalised(path: Path) -> str:
    return path.read_bytes().decode("utf-8").replace("\r\n", "\n")


def missing_targets() -> list[str]:
    return ["%s: not found in %s" % (name, path.name) for name, path, old, new, _exp, _why in MUTATIONS
            for part, _ in edits_of(old, new) if part not in normalised(path)]


def edits_of(old, new):
    return old if isinstance(old, tuple) else ((old, new),)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--check-targets", action="store_true", help="only confirm every guard finds its text")
    parser.add_argument("--match", default="", help="comma separated words; run only the guards whose name holds one")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    problems = missing_targets()
    if problems:
        print("update this file before mutating:\n  " + "\n  ".join(problems))
        return 1
    if args.check_targets:
        print(f"all {len(MUTATIONS)} guards find their target")
        return 0

    match = [w for w in args.match.split(",") if w] or None
    originals = {path: path.read_bytes() for path in {m[1] for m in MUTATIONS}}

    def _terminate(signum, frame):
        raise SystemExit(128 + signum)

    try:
        signal.signal(signal.SIGTERM, _terminate)
    except ValueError:
        pass

    killed = survived = wrong_test = 0
    try:
        green, _ = run_suite(BASELINE_TIMEOUT_SECONDS)
        if green is not True:
            print("baseline suite is RED, skipped or hung, fix that before mutating")
            return 1
        print("baseline: green")
        ran = 0
        for name, path, old, new, expected, why in MUTATIONS:
            if match and not any(word in name for word in match):
                continue
            ran += 1
            original = originals[path]
            crlf = b"\r\n" in original
            text = original.decode("utf-8").replace("\r\n", "\n")
            mutated = text
            for part, replacement in edits_of(old, new):
                mutated = mutated.replace(part, replacement, 1)
            assert mutated != text, f"{name}: the mutation changed nothing, so a green result would mean nothing"
            if crlf:
                mutated = mutated.replace("\n", "\r\n")
            try:
                path.write_bytes(mutated.encode("utf-8"))
                green, failed = run_suite()
            finally:
                path.write_bytes(original)
            if green is None:
                print(f"[ok]   {name}: suite HUNG, so the guard also stops an endless loop")
                killed += 1
            elif green:
                print(f"[FAIL] {name}: suite stayed GREEN, so nothing tests that {why}")
                survived += 1
            elif any(frag in test for test in failed for frag in expected):
                print(f"[ok]   {name}: went red in the expected test ({failed[0].split('::')[-1][:70]})")
                killed += 1
            else:
                print(f"[FAIL] {name}: the suite went red but not in {expected}; failed: {failed[:4]}")
                wrong_test += 1

        print()
        green, _ = run_suite(BASELINE_TIMEOUT_SECONDS)
        if green is not True:
            print("suite is RED or hung after restoring, a mutation leaked")
            return 1
        print("source restored, suite green again")
        print(f"mutants run {ran}: killed {killed}, survived {survived}, killed by the wrong test {wrong_test}")
        bad = survived + wrong_test
        print(f"mutation control: {'PASS' if bad == 0 else str(bad) + ' UNTESTED GUARD(S)'}")
        return 1 if bad else 0
    finally:
        for path, original in originals.items():
            if path.read_bytes() != original:
                path.write_bytes(original)


if __name__ == "__main__":
    import mutation_tree
    sys.exit(mutation_tree.run(main, __file__))
