# LIFESPAN: permanent (the repo's own mutation check for the Shopee, Lazada and TikTok Shop connectors, run by hand and in CI with --check-targets)
"""Mutation control for the Shopee, Lazada and TikTok Shop connectors and their shared tally: break each guard one at a time and prove the tests notice.

It follows tests/mutation_check_commerce_erp.py. It needs no database and no Docker, runs only the connector's own test file, and demands more than "the suite went red":
each mutant names the test that must be among the failures, so a guard cannot be "covered" by an unrelated test that happens to break.

THIS EDITS THE SOURCE FILES IN PLACE. It writes each mutation into the real file, runs the tests, and writes the original bytes back. Run it in a COPY of the
repository, never in a tree a sync might commit: a killed process can leave a weakened guard in the source, and `git diff` is how to check. A normal exit, Ctrl-C and
SIGTERM all restore the files first.

    python tests/mutation_check_marketplaces.py --check-targets      only confirm every guard finds its text
    python tests/mutation_check_marketplaces.py --match shopee       only the guards whose name holds a word
    python tests/mutation_check_marketplaces.py                      every guard
"""
from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONN = ROOT / "app" / "connectors"
SH, LZ, TT, MC = CONN / "shopee.py", CONN / "lazada.py", CONN / "tiktok_shop.py", CONN / "marketplace_common.py"
SUITES = {
    SH: ["tests/test_shopee_connector.py"],
    LZ: ["tests/test_lazada_connector.py"],
    TT: ["tests/test_tiktok_shop_connector.py"],
    MC: ["tests/test_shopee_connector.py", "tests/test_lazada_connector.py", "tests/test_tiktok_shop_connector.py"],
}
BASELINE_TIMEOUT_SECONDS = 240
MUTANT_TIMEOUT_SECONDS = 180


def venv_python() -> Path:
    rel = ("Scripts", "python.exe") if os.name == "nt" else ("bin", "python")
    candidate = ROOT.joinpath(".venv", *rel)
    return candidate if candidate.exists() else Path(sys.executable)


PY = venv_python()
UTC8 = 'timezone(__import__("datetime").timedelta(hours=8))'

# (file, name, [(old, new), ...], test-name fragments of which at least one must fail, why it matters)
MUTATIONS = [
    # ------------------------------------------------------------------ shared: the tally and the pieces
    (MC, "shared two currencies accepted", [("if len(self.currencies) > 1:", "if len(self.currencies) > 5:")],
     ["two_currencies"], "money of two currencies must never be added together"),
    (MC, "shared net sales adds refunds", [("gross - refunds, currency, raw", "gross + refunds, currency, raw")],
     ["net_sales_is_gross_less", "random_worlds"], "net sales is gross less refunds"),
    (MC, "shared money written without a currency", [("            if currency is not None:\n                out.append", "            if True:\n                out.append")],
     ["no_order", "random_worlds"], "money with no currency is refused, so an empty window writes counts only"),
    (MC, "shared units not added", [("row[2] += units", "row[2] += 0")],
     ["orders_are_counted_per_utc", "random_worlds"], "units sold are summed per day"),
    (MC, "shared pieces overlap", [("        cursor = nxt\n", "        cursor = nxt - timedelta(seconds=1)\n")],
     ["15_days"], "the 15 day pieces are half open and never overlap"),
    (MC, "shared empty window accepted", [("if window_end <= window_start:", "if window_end < window_start:")],
     ["empty_window", "cursor_are_refused"], "an empty window is refused"),
    # ------------------------------------------------------------------ Shopee: the signature and the requests
    (SH, "shopee signature drops the shop", [('base += "%s%s" % (access_token, shop_id)', 'base += "%s" % access_token')],
     ["hmac_of_the_concatenated", "stand_in_recomputes", "random_worlds"], "a shop call signs the token and the shop id"),
    (SH, "shopee signature uppercase", [("hmac.new(partner_key.encode(), base.encode(), hashlib.sha256).hexdigest()", "hmac.new(partner_key.encode(), base.encode(), hashlib.sha256).hexdigest().upper()")],
     ["hmac_of_the_concatenated", "stand_in_recomputes"], "the signature is lowercase hex"),
    (SH, "shopee end second included", [("str(epoch(hi) - 1)", "str(epoch(hi))")],
     ["list_query", "15_days", "random_worlds"], "time_to is one second before the next piece"),
    (SH, "shopee pieces of 16 days", [("MAX_RANGE_DAYS = 15", "MAX_RANGE_DAYS = 16")],
     ["15_days", "random_worlds"], "Shopee refuses a range over 15 days"),
    (SH, "shopee cursor not sent", [('params["cursor"] = cursor', "pass")],
     ["cursor_is_followed", "random_worlds"], "the next page is asked for with the cursor"),
    (SH, "shopee more flag ignored", [('if not response.get("more"):\n                    break', "if True:\n                    break")],
     ["cursor_is_followed", "random_worlds"], "paging runs until more is false"),
    (SH, "shopee repeated order accepted", [('if sn in seen:\n                        raise UpstreamBroken("order %s appears twice" % sn)', 'if False:\n                        raise UpstreamBroken("order %s appears twice" % sn)')],
     ["repeated_in_the_list"], "an order read twice would be counted twice"),
    (SH, "shopee detail batch of 51", [("DETAIL_BATCH = 50", "DETAIL_BATCH = 51")],
     ["batches_of_at_most_50", "random_worlds"], "get_order_detail takes at most 50 numbers"),
    (SH, "shopee short detail accepted", [("if got != set(batch) or len(orders) != len(batch):", "if False:")],
     ["misses_an_order"], "every order asked for must come back"),
    (SH, "shopee more without cursor accepted", [('if not isinstance(cursor, str) or not cursor:\n                    raise UpstreamBroken("more is true but next_cursor is empty")', 'if False:\n                    raise UpstreamBroken("more is true but next_cursor is empty")')],
     ["more_true_with_no_cursor"], "a listing that cannot continue is refused, not looped"),
    # ------------------------------------------------------------------ Shopee: the orders and the money
    (SH, "shopee day not utc", [("placed = datetime.fromtimestamp(created, tz=timezone.utc)", "placed = datetime.fromtimestamp(created, tz=%s)" % UTC8)],
     ["per_utc_creation_day", "random_worlds"], "a day is the UTC day of the creation"),
    (SH, "shopee cancelled counted", [('if status == "CANCELLED":', "if False:")],
     ["cancelled_orders_are_counted_apart", "random_worlds"], "a cancelled order is not a sale"),
    (SH, "shopee unpaid counted", [('if status == "UNPAID":', "if False:")],
     ["cancelled_orders_are_counted_apart", "random_worlds"], "an unpaid order is not a sale"),
    (SH, "shopee return not multiplied", [('refund_value += to_decimal(item.get("model_discounted_price"), "model_discounted_price of order %s" % sn) * returned',
                                           'refund_value += to_decimal(item.get("model_discounted_price"), "model_discounted_price of order %s" % sn)')],
     ["returned_item", "random_worlds"], "a refund is the returned quantity at its price"),
    (SH, "shopee missing total refused", [('minor_units(total, currency, "total_amount of order %s" % sn) if total is not None else 0', 'minor_units(total, currency, "total_amount of order %s" % sn)')],
     ["no_total_yet", "random_worlds"], "a paid order whose total is not in yet still counts"),
    # ------------------------------------------------------------------ Shopee: the tokens and the errors
    (SH, "shopee refused token not renewed", [('raise AuthExpired("Shopee refused the access token")', 'raise AuthRevoked("Shopee refused the access token")')],
     ["refused_access_token_is_renewed", "random_worlds"], "a refused access token is renewed by the refresh token"),
    (SH, "shopee any auth error renewed", [('if "access_token" in message and "refresh" not in message:', "if True:")],
     ["not_about_the_access_token"], "a bad signature is not cured by a refresh"),
    (SH, "shopee renewal looped", [("if attempt == 1:\n                    raise", "if False:\n                    raise")],
     ["still_refused_after_a_renewal"], "a renewed token that is refused again stops the call"),
    (SH, "shopee refresh without a lock", [("if self._access.reveal() != stale:\n                return", "if False:\n                return")],
     ["concurrent_callers"], "a single use refresh token cannot be spent twice"),
    (SH, "shopee new refresh token dropped", [("self._access, self._refresh = Secret(access), Secret(new_refresh)", "self._access = Secret(access)")],
     ["handed_on", "spent_so_a_second"], "the rotated refresh token is kept"),
    (SH, "shopee new pair not handed on", [("if self._on_tokens is not None:", "if False:")],
     ["handed_on"], "the caller stores every new pair"),
    (SH, "shopee expiry ignored", [("self._now() >= self._expires_at - TOKEN_SKEW_SECONDS", "self._now() >= self._expires_at + 10**9")],
     ["near_its_end"], "a token near its end is renewed before the call"),
    (SH, "shopee 429 not retried", [('if http == 429:\n            return Retry(retry_after(response), "HTTP 429")', "if False:\n            return Retry(retry_after(response), \"HTTP 429\")")],
     ["429"], "a 429 waits and is retried"),
    (SH, "shopee 5xx not retried", [("if http >= 500:", "if http >= 600:")],
     ["503_is_retried"], "a vendor 5xx is retried a bounded number of times"),
    (SH, "shopee error_server not retried", [('if name in ("error_server", "error_network"):', 'if name in ("error_network",):')],
     ["error_server_in_the_body"], "error_server in a 200 is retried"),
    (SH, "shopee permission error not revoked", [('if name == "error_permission":', "if False:")],
     ["error_permission"], "a missing permission needs a person"),
    # ------------------------------------------------------------------ Lazada: the signature and the requests
    (LZ, "lazada signature lowercase", [(".hexdigest().upper()", ".hexdigest()")],
     ["worked_example", "stand_in_recomputes"], "the signature is uppercase hex"),
    (LZ, "lazada parameters unsorted", [("for k in sorted(params) if k != \"sign\"", "for k in params if k != \"sign\"")],
     ["worked_example"], "the parameters are signed in name order"),
    (LZ, "lazada sign parameter signed", [('if k != "sign" and params[k] not in (None, "")', 'if params[k] not in (None, "")')],
     ["ignores_the_sign"], "the sign parameter is not part of its own signature"),
    (LZ, "lazada end second included", [('_iso(end - timedelta(seconds=1))', "_iso(end)")],
     ["end_second_boundary", "documented_ones"], "created_before is inclusive, so the window ends a second early"),
    (LZ, "lazada offset not advanced", [("offset += len(orders)", "offset += 0")],
     ["offset_paging", "random_worlds"], "the next page is asked for at the next offset"),
    (LZ, "lazada count total ignored", [("if not orders or offset >= total:", "if not orders:")],
     ["offset_paging"], "paging stops at countTotal"),
    (LZ, "lazada items batch of 51", [("ITEMS_BATCH = 50", "ITEMS_BATCH = 51")],
     ["batches_of_at_most_50", "random_worlds"], "GetMultipleOrderItems takes at most 50 orders"),
    (LZ, "lazada short items accepted", [("if set(by_id) != set(ids) or len(rows) != len(ids):", "if False:")],
     ["misses_an_order"], "every order asked for must come back"),
    (LZ, "lazada repeated order accepted", [('if ident in seen:\n                    raise UpstreamBroken("order %s appears twice" % ident)', 'if False:\n                    raise UpstreamBroken("order %s appears twice" % ident)')],
     ["repeated_across_pages"], "an order read twice would be counted twice"),
    # ------------------------------------------------------------------ Lazada: the orders and the money
    (LZ, "lazada day not utc", [("    return moment.astimezone(timezone.utc)\n\n\nclass", "    return moment\n\n\nclass")],
     ["utc_creation_day", "another_offset", "random_worlds"], "a day is the UTC day of the creation"),
    (LZ, "lazada naive time accepted", [("if moment.tzinfo is None:", "if False:")],
     ["malformed_or_out_of_window"], "a time with no offset cannot be placed on a UTC day"),
    (LZ, "lazada all cancelled counted as an order", [("if all(s == CANCELLED for s in statuses):", "if False:")],
     ["cancelled_unpaid", "random_worlds"], "an order whose items are all cancelled is a cancelled order"),
    (LZ, "lazada unpaid counted", [("elif all(s == UNPAID for s in statuses):", "elif False:")],
     ["cancelled_unpaid", "random_worlds"], "an unpaid order is not a sale"),
    (LZ, "lazada cancelled items counted", [("if status in (CANCELLED, UNPAID):\n                continue", "if False:\n                continue")],
     ["cancelled_unpaid", "random_worlds"], "a cancelled item is neither a unit nor money"),
    (LZ, "lazada shipped back not a refund", [('RETURNED = frozenset({"returned", "shipped_back_success"})', 'RETURNED = frozenset({"returned"})')],
     ["returned_item", "random_worlds"], "an item shipped back is a refund"),
    # ------------------------------------------------------------------ Lazada: the tokens and the errors
    (LZ, "lazada refused token not renewed", [('raise AuthExpired("Lazada refused the access token")', 'raise AuthRevoked("Lazada refused the access token")')],
     ["illegal_access_token_is_renewed", "random_worlds"], "a refused access token is renewed by the refresh token"),
    (LZ, "lazada refused refresh token retried", [('if code in ("IllegalRefreshToken", "AUTH_TYPE_UNSUPPORTED"):', 'if code in ("AUTH_TYPE_UNSUPPORTED",):')],
     ["codes_that_need_a_person", "spent_refresh_token"], "a refused refresh token needs a person"),
    (LZ, "lazada call limit not retried", [('if code == "ApiCallLimit":', "if False:")],
     ["api_call_limit"], "a call limit in a 200 is retried with a bound"),
    (LZ, "lazada 5xx not retried", [("if http >= 500:", "if http >= 600:")],
     ["503_and_a_dropped"], "a vendor 5xx is retried"),
    (LZ, "lazada refresh without a lock", [("if self._access.reveal() != stale:\n                return", "if False:\n                return")],
     ["concurrent_callers"], "concurrent callers renew once"),
    (LZ, "lazada new refresh token dropped", [("self._access, self._refresh = Secret(access), Secret(refresh)", "self._access = Secret(access)")],
     ["handed_on"], "the new refresh token is kept"),
    (LZ, "lazada expiry ignored", [("epoch(self._clock()) >= self._expires_at - TOKEN_SKEW_SECONDS", "epoch(self._clock()) >= self._expires_at + 10**9")],
     ["near_its_known_end"], "a token near its end is renewed before the call"),
    # ------------------------------------------------------------------ TikTok Shop: the signature and the requests
    (TT, "tiktok signature drops the body", [("+ body + app_secret.encode()", "+ app_secret.encode()")],
     ["one_changed_body_byte", "exact_body", "depends_on_the_path"], "the exact body bytes are signed"),
    (TT, "tiktok signature keeps the access token", [('if k not in ("sign", "access_token"))', 'if k not in ("sign",))')],
     ["worked_example", "leaves_out_sign"], "the access token is outside the signed string"),
    (TT, "tiktok signature without the secret wrap", [("text = app_secret.encode() + path.encode()", "text = path.encode()")],
     ["worked_example"], "the secret opens and closes the signed string"),
    (TT, "tiktok token header renamed", [('"x-tts-access-token": self._access.reveal()', '"x-tts-token": self._access.reveal()')],
     ["header_token"], "the access token goes in x-tts-access-token"),
    (TT, "tiktok body not compact", [('json.dumps(body, separators=(",", ":"))', "json.dumps(body)")],
     ["exact_body"], "the body signed and sent is the compact JSON"),
    (TT, "tiktok end second included", [('"create_time_lt": epoch(end)}', '"create_time_lt": epoch(end) + 1}')],
     ["on_or_after_and_before", "exact_body"], "create_time_lt is exclusive, so the next window owns its first second"),
    (TT, "tiktok shop cipher not sent", [('if shop:\n                q["shop_cipher"] = self.shop_cipher', "if False:\n                q[\"shop_cipher\"] = self.shop_cipher")],
     ["every_call_carries"], "an order call names its shop"),
    (TT, "tiktok page token not sent", [('query["page_token"] = token', "pass")],
     ["page_token_is_followed", "random_worlds"], "the next page is asked for with the token"),
    (TT, "tiktok paging stops after one page", [("if not token:\n                break", "if True:\n                break")],
     ["page_token_is_followed", "random_worlds"], "paging runs until the token is empty"),
    (TT, "tiktok total count unchecked", [('if isinstance(payload.get("total_count"), int) and payload["total_count"] != len(seen):', "if False:")],
     ["total_count"], "a total that does not match the orders read is refused"),
    (TT, "tiktok repeated order accepted", [('if ident in seen:\n            raise UpstreamBroken("order %s appears twice" % ident)', 'if False:\n            raise UpstreamBroken("order %s appears twice" % ident)')],
     ["repeated_across_pages"], "an order read twice would be counted twice"),
    # ------------------------------------------------------------------ TikTok Shop: the orders and the money
    (TT, "tiktok day not utc", [("placed = datetime.fromtimestamp(created, tz=timezone.utc)", "placed = datetime.fromtimestamp(created, tz=%s)" % UTC8)],
     ["per_utc_creation_day", "edges", "random_worlds"], "a day is the UTC day of the creation"),
    (TT, "tiktok cancelled counted", [('if status == "CANCELLED":', "if False:")],
     ["cancelled_orders_are_counted_apart", "random_worlds"], "a cancelled order is not a sale"),
    (TT, "tiktok unpaid counted", [('if status == "UNPAID":', "if False:")],
     ["cancelled_orders_are_counted_apart", "random_worlds"], "an unpaid order is not a sale"),
    (TT, "tiktok cancelled line items counted", [('if item.get("display_status") != "CANCELLED":', "if True:")],
     ["utc_creation_day", "random_worlds"], "a cancelled unit is not sold"),
    (TT, "tiktok refunds written", [("with_refunds=False", "with_refunds=True")],
     ["no_refund_or_net_sales", "random_worlds"], "the saved pages hold no refunded amount, so none is claimed"),
    # ------------------------------------------------------------------ TikTok Shop: the tokens and the errors
    (TT, "tiktok expired token not renewed", [('raise AuthExpired("TikTok Shop refused the access token (code %s)" % code)', 'raise AuthRevoked("TikTok Shop refused the access token (code %s)" % code)')],
     ["expired_access_token_is_renewed", "header_token_in_a_36009004"], "a refused access token is renewed by the refresh token"),
    (TT, "tiktok header message not recognised", [('if code == 105002 or (code == 36009004 and ("access_token header is invalid" in message or "x-tts-access-token header is invalid" in message)):', "if code == 105002:")],
     ["36009004_is_renewed"], "the reused code 36009004 is told apart by its message"),
    (TT, "tiktok every 36009004 revoked", [('or (code == 36009004 and ("signature" in message or "app_key" in message))', "or code == 36009004")],
     ["timestamp", "parameter_or_unknown"], "a timestamp refusal is a clock problem, not a revoked login"),
    (TT, "tiktok rate code ignored", [("if http == 429 or code == 36009002:", "if http == 429:")],
     ["36009002"], "business code 36009002 is a rate limit even inside a 200"),
    (TT, "tiktok 5xx not retried", [("if http in (502, 503, 504) or http >= 500 or code in (36009003, 36009007, 10006402):", "if code in (36009003, 36009007, 10006402):")],
     ["503_and_a_dropped"], "a vendor 5xx is retried"),
    (TT, "tiktok refresh without a lock", [("if self._access.reveal() != stale:\n                return", "if False:\n                return")],
     ["concurrent_callers"], "concurrent callers renew once"),
    (TT, "tiktok new refresh token dropped", [("self._access, self._refresh, self._expires_at = Secret(access), Secret(refresh), expires", "self._access, self._expires_at = Secret(access), expires")],
     ["expired_access_token_is_renewed"], "the new refresh token is kept"),
    (TT, "tiktok expiry ignored", [("self._now() >= self._expires_at - TOKEN_SKEW_SECONDS", "self._now() >= self._expires_at + 10**9")],
     ["near_its_known_end"], "a token near its end is renewed before the call"),
    (TT, "tiktok refresh expiry unchecked", [("or expires <= self._now():", "or False:")],
     ["without_a_usable_token_pair"], "a refresh answer with no usable expiry is refused"),
    (TT, "tiktok unlisted shop accepted", [("if mine is None:", "if False:")],
     ["unlisted_shop"], "verify refuses a shop the token is not authorised for"),
]


def _clean_bytecode() -> None:
    for stale in (CONN / "__pycache__").glob("*.pyc"):
        if stale.name.split(".")[0] in {p.stem for p in SUITES}:
            stale.unlink(missing_ok=True)


def run_suite(target: Path, timeout: int = MUTANT_TIMEOUT_SECONDS, stop_first: bool = True):
    """Returns (all_green, failed test names), or (None, []) when the run hung."""
    _clean_bytecode()
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    cmd = [str(PY), "-B", "-m", "pytest", *SUITES[target], "-q", "--tb=no", "-rf", "-p", "no:cacheprovider"] + (["-x"] if stop_first else [])
    try:
        r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return None, []
    failed = [line.split(" ", 1)[1] for line in r.stdout.splitlines() if line.startswith("FAILED ")]
    return r.returncode == 0, failed


def missing_targets() -> list[str]:
    """Guards whose old text is gone from its file, or that change nothing. Such a guard proves nothing."""
    texts = {p: p.read_text(encoding="utf-8").replace("\r\n", "\n") for p in SUITES}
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
    originals = {p: p.read_bytes() for p in SUITES}

    def _terminate(signum, frame):
        raise SystemExit(128 + signum)

    try:
        signal.signal(signal.SIGTERM, _terminate)
    except ValueError:
        pass

    killed = survived = wrong_test = 0
    try:
        wanted = {t for t, name, *_ in MUTATIONS if not match or any(w in name for w in match)}
        for target in SUITES:
            if target not in wanted:
                continue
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
            if target not in wanted:
                continue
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
    import mutation_tree
    sys.exit(mutation_tree.run(main, __file__))
