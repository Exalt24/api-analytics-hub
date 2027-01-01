# LIFESPAN: permanent (the repo's own mutation check for the Amazon Selling Partner API and Odoo connectors, run by hand and in CI with --check-targets)
"""Mutation control for app/connectors/amazon_sp_api.py and app/connectors/odoo.py: break each guard one at a time and prove the tests notice.

It follows tests/mutation_check_harvest_graph.py. It needs no database and no Docker, runs only the connector's own test file, and demands more than "the suite went red":
each mutant names the test that must be among the failures, so a guard cannot be "covered" by an unrelated test that happens to break.

THIS EDITS THE TWO SOURCE FILES IN PLACE. It writes each mutation into the real file, runs the tests, and writes the original bytes back. Run it in a COPY of the
repository, never in a tree a sync might commit: a killed process can leave a weakened guard in the source, and `git diff` is how to check. A normal exit, Ctrl-C and
SIGTERM all restore the files first.

    python tests/mutation_check_commerce_erp.py --check-targets      only confirm every guard finds its text
    python tests/mutation_check_commerce_erp.py --match token,page   only the guards whose name holds a word
    python tests/mutation_check_commerce_erp.py                      every guard
"""
from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AZ = ROOT / "app" / "connectors" / "amazon_sp_api.py"
OD = ROOT / "app" / "connectors" / "odoo.py"
SUITES = {AZ: "tests/test_amazon_sp_api_connector.py", OD: "tests/test_odoo_connector.py"}
BASELINE_TIMEOUT_SECONDS = 240
MUTANT_TIMEOUT_SECONDS = 180


def venv_python() -> Path:
    rel = ("Scripts", "python.exe") if os.name == "nt" else ("bin", "python")
    candidate = ROOT.joinpath(".venv", *rel)
    return candidate if candidate.exists() else Path(sys.executable)


PY = venv_python()

# (file, name, [(old, new), ...], test-name fragments of which at least one must fail, why it matters)
MUTATIONS = [
    # ------------------------------------------------------------------ Amazon: the window
    (AZ, "amazon end midnight kept", [("if placed == end:\n                continue", "if False:\n                continue")],
     ["end_midnight"], "CreatedBefore is inclusive, so an order at the end midnight is the next window's"),
    (AZ, "amazon window too fresh", [("cutoff = self._clock() - MIN_AGE - timedelta(seconds=30)", "cutoff = self._clock() - timedelta(seconds=30)")],
     ["two_minutes"], "Amazon refuses a CreatedBefore less than two minutes old"),
    (AZ, "amazon purchase day not utc", [("    return moment.astimezone(timezone.utc)\n\n\ndef _error_code", "    return moment\n\n\ndef _error_code")],
     ["another_offset", "random_worlds"], "a day is the UTC day of the purchase"),
    (AZ, "amazon cancelled counted", [('if status == "Canceled":', "if False:")],
     ["cancelled_order", "random_worlds"], "an order that was cancelled is not a sale"),
    (AZ, "amazon marketplaces cut to one", [('"MarketplaceIds": ",".join(self.marketplace_ids), "CreatedAfter": _iso(start)', '"MarketplaceIds": self.marketplace_ids[0], "CreatedAfter": _iso(start)')],
     ["only_the_asked"], "every marketplace the seller named is read"),
    # ------------------------------------------------------------------ Amazon: the token
    (AZ, "amazon token never reused", [("now < self._token_until - TOKEN_SKEW", "False")],
     ["token_still_good", "one_token"], "a token lasts an hour and the token endpoint is rate limited"),
    (AZ, "amazon expired token reused", [("now < self._token_until - TOKEN_SKEW", "now < self._token_until + timedelta(days=3650)")],
     ["expired_one", "token_expiry"], "a token that ended is asked for again"),
    (AZ, "amazon token grant changed", [('"grant_type": "refresh_token"', '"grant_type": "client_credentials"')],
     ["token_request"], "the seller's refresh token is how Login with Amazon is asked"),
    (AZ, "amazon access token header renamed", [('"x-amz-access-token": await self._bearer()', '"x-amz-token": await self._bearer()')],
     ["three_headers"], "the access token goes in x-amz-access-token"),
    (AZ, "amazon token type unchecked", [('or kind.lower() != "bearer":', "or False:")],
     ["token_answer_that_is_not"], "only a bearer token is accepted"),
    (AZ, "amazon lwa 400 not revoked", [("if http in (400, 401, 403):", "if http in (401, 403):")],
     ["login_with_amazon_refusing"], "a refused refresh token is not retried"),
    # ------------------------------------------------------------------ Amazon: the errors and the limit
    (AZ, "amazon 429 without header is not a minute", [('(DEFAULT_429_WAIT if http == 429 else None)', "None")],
     ["no_retry_after"], "a throttled call with no header waits a minute and the runner owns it"),
    (AZ, "amazon 401 keeps the token", [("self._token = None\n            raise AuthExpired(\"the access token was rejected", "raise AuthExpired(\"the access token was rejected")],
     ["401_is_an_expired"], "a rejected token is dropped so the next call asks for a new one"),
    (AZ, "amazon every 403 expired", [('if "expired" in code.lower() or code in ("InvalidToken", "Unauthorized"):', "if True:")],
     ["403_with"], "a 403 for no access is not an expired token"),
    (AZ, "amazon rate limit dropped", [('self.rate_limit = response.headers.get("x-amzn-RateLimit-Limit") or self.rate_limit', "self.rate_limit = self.rate_limit")],
     ["rate_limit_header"], "the runner reads the limit Amazon reports"),
    # ------------------------------------------------------------------ Amazon: the pages and the money
    (AZ, "amazon next token not sent", [('params = {**params, "NextToken": token}', "params = {**params}")],
     ["next_token"], "the next page is asked for with the token"),
    (AZ, "amazon repeated order accepted", [("if ident in ids:\n                raise UpstreamBroken(\"order %s appears twice\"", "if False:\n                raise UpstreamBroken(\"order %s appears twice\"")],
     ["repeated_across_pages"], "an order read twice would be counted twice"),
    (AZ, "amazon two currencies added together", [("revenues[placed.date(), currency] = revenues.get((placed.date(), currency), 0) + amount", "revenues[placed.date(), \"USD\"] = revenues.get((placed.date(), \"USD\"), 0) + amount")],
     ["two_currencies"], "money in two currencies cannot be added"),
    (AZ, "amazon eu endpoint wrong", [('"eu": "https://sellingpartnerapi-eu.amazon.com"', '"eu": "https://sellingpartnerapi-na.amazon.com"')],
     ["region_picks"], "the region picks the documented host"),
    # ------------------------------------------------------------------ Odoo: the query
    (OD, "odoo window end inclusive", [('["date_order", "<", end.strftime', '["date_order", "<=", end.strftime')],
     ["half_open", "random_worlds", "documented_one"], "the window is half open"),
    (OD, "odoo state filter dropped", [('domain = [["state", "in", CONFIRMED], ["date_order", ">=",', 'domain = [["date_order", ">=",')],
     ["quotation", "random_worlds", "documented_one"], "a quotation or a cancelled order is not a sale"),
    (OD, "odoo order not stable", [('"order": "date_order, id"', '"order": "id"')],
     ["documented_one", "pages_are_read"], "paging by offset needs a stable order"),
    (OD, "odoo short page rule", [("if len(rows) < PAGE_SIZE:", "if len(rows) <= PAGE_SIZE:")],
     ["pages_are_read", "random_worlds"], "a full page is followed by another read"),
    (OD, "odoo offset not advanced", [("offset += PAGE_SIZE", "offset += 1")],
     ["pages_are_read", "random_worlds"], "each page starts where the last one ended"),
    (OD, "odoo float read as float", [("json.loads(text, parse_float=Decimal)", "json.loads(text)")],
     ["tenths", "exact_minor"], "a sum of tenths is exact only as a decimal"),
    (OD, "odoo string amount accepted", [("if isinstance(total, str):", "if False:")],
     ["malformed_order"], "a Monetary field is a JSON number"),
    (OD, "odoo two currencies added together", [("amounts[placed.date(), currency] = amounts.get((placed.date(), currency), 0) + amount", "amounts[placed.date(), \"USD\"] = amounts.get((placed.date(), \"USD\"), 0) + amount")],
     ["two_currencies"], "money in two currencies cannot be added"),
    (OD, "odoo repeated order accepted", [("if ident in ids:\n                raise UpstreamBroken(\"sales order %d appears twice\"", "if False:\n                raise UpstreamBroken(\"sales order %d appears twice\"")],
     ["repeated_order"], "an order read twice would be counted twice"),
    (OD, "odoo outside window accepted", [("if not start <= placed < end:", "if False:")],
     ["malformed_order", "random_worlds"], "an order outside the window is a broken answer"),
    # ------------------------------------------------------------------ Odoo: the request and the errors
    (OD, "odoo bearer word dropped", [('"Authorization": "bearer " + self._key.reveal()', '"Authorization": self._key.reveal()')],
     ["documented_one"], "Odoo reads the key as a bearer token"),
    (OD, "odoo database header dropped", [('headers["X-Odoo-Database"] = self.database', 'headers["X-Db"] = self.database')],
     ["documented_one", "database"], "a server with several databases needs to be told which"),
    (OD, "odoo 401 retried", [("if http == 401:\n            raise AuthExpired", "if http == 4010:\n            raise AuthExpired")],
     ["401"], "a refused key is not something a retry can fix"),
    (OD, "odoo bad domain retried", [("if http >= 500 and name in _REQUEST_BUGS:", "if False and name in _REQUEST_BUGS:")],
     ["bad_domain"], "a query Odoo cannot run fails the same way again"),
    (OD, "odoo key in repr", [('"OdooConnector(base_url=%r, database=%r)" % (self._base, self.database)', '"OdooConnector(base_url=%r, database=%r, key=%r)" % (self._base, self.database, self._key.reveal())')],
     ["never_reaches", "registry"], "a key must not reach a log line"),
    (OD, "odoo cursor ignored", [('if cursor:\n            raise ValueError("the Odoo', 'if False:\n            raise ValueError("the Odoo')],
     ["empty_window_and_a_cursor"], "a cursor that cannot be resumed is refused, not ignored"),
    (OD, "odoo zero day carries money", [("if currency is not None:\n                points.append(CanonicalPoint(\"odoo_order_amount\"", "if True:\n                points.append(CanonicalPoint(\"odoo_order_amount\"")],
     ["no_order"], "money with no currency is refused, so an empty window writes counts only"),
]


def _clean_bytecode() -> None:
    for stale in list((ROOT / "app" / "connectors" / "__pycache__").glob("amazon_sp_api.*.pyc")) + list((ROOT / "app" / "connectors" / "__pycache__").glob("odoo.*.pyc")):
        stale.unlink(missing_ok=True)


def run_suite(target: Path, timeout: int = MUTANT_TIMEOUT_SECONDS, stop_first: bool = True):
    """Returns (all_green, failed test names), or (None, []) when the run hung."""
    _clean_bytecode()
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    cmd = [str(PY), "-B", "-m", "pytest", SUITES[target], "-q", "--tb=no", "-rf", "-p", "no:cacheprovider"] + (["-x"] if stop_first else [])
    try:
        r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return None, []
    failed = [line.split(" ", 1)[1] for line in r.stdout.splitlines() if line.startswith("FAILED ")]
    return r.returncode == 0, failed


def missing_targets() -> list[str]:
    """Guards whose old text is gone from its file, or that change nothing. Such a guard proves nothing."""
    texts = {AZ: AZ.read_text(encoding="utf-8").replace("\r\n", "\n"), OD: OD.read_text(encoding="utf-8").replace("\r\n", "\n")}
    problems = []
    for target, name, edits, *_ in MUTATIONS:
        for old, new in edits:
            if texts[target].count(old) != 1:
                problems.append(f"{name}: its target text appears {texts[target].count(old)} times in {target.name}, it must appear once")
            elif old == new:
                problems.append(f"{name}: the mutation changes nothing")
    return problems


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
    parser.add_argument("--check-targets", action="store_true", help="only check that every guard finds its target text, edit nothing")
    parser.add_argument("--match", help="comma separated words; only guards whose name holds one run")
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

    match = args.match.split(",") if args.match else None
    originals = {AZ: AZ.read_bytes(), OD: OD.read_bytes()}

    def _terminate(signum, frame):
        raise SystemExit(128 + signum)

    try:
        signal.signal(signal.SIGTERM, _terminate)
    except ValueError:
        pass

    killed = survived = wrong_test = 0
    try:
        for target in SUITES:
            green, _ = run_suite(target, BASELINE_TIMEOUT_SECONDS)
            if green is not True:
                print(f"baseline suite for {target.name} is RED or hung, fix that before mutating")
                return 1
        print("baseline: green")
        ran = 0
        for target, name, edits, expected, why in MUTATIONS:
            if match and not any(word in name for word in match):
                continue
            ran += 1
            original = originals[target]
            crlf = b"\r\n" in original
            text = original.decode("utf-8").replace("\r\n", "\n")
            mutated = text
            for old, new in edits:
                mutated = mutated.replace(old, new, 1)
            assert mutated != text, f"{name}: the mutation changed nothing, so a green result would mean nothing"
            if crlf:
                mutated = mutated.replace("\n", "\r\n")
            try:
                target.write_bytes(mutated.encode("utf-8"))
                green, failed = run_suite(target, stop_first=False)
            finally:
                target.write_bytes(original)
            if green is None:
                print(f"[ok]   {name}: suite HUNG, so the guard also stops an endless loop")
                killed += 1
            elif green:
                print(f"[FAIL] {name}: suite stayed GREEN, so nothing tests that {why}")
                survived += 1
            elif any(frag in test for test in failed for frag in expected):
                print(f"[ok]   {name}: failed {len(failed)} test(s), including the expected one")
                killed += 1
            else:
                print(f"[FAIL] {name}: the suite went red but not in {expected}; failed: {failed[:4]}")
                wrong_test += 1

        print()
        for target in SUITES:
            green, _ = run_suite(target, BASELINE_TIMEOUT_SECONDS)
            if green is not True:
                print("suite is RED or hung after restoring, a mutation leaked")
                return 1
        print("source restored, suites green again")
        print(f"mutants run {ran}: killed {killed}, survived {survived}, killed by the wrong test {wrong_test}")
        bad = survived + wrong_test
        print(f"mutation control: {'PASS' if bad == 0 else str(bad) + ' UNTESTED GUARD(S)'}")
        return 1 if bad else 0
    finally:
        for target, data in originals.items():
            target.write_bytes(data)


if __name__ == "__main__":
    sys.exit(main())
