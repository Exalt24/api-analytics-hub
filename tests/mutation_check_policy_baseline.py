# LIFESPAN: permanent (the repo's own mutation check for the policy baseline: the comparison, the Graph reader, the report and the command line; run by hand and in CI with --check-targets)
"""Mutation control for app/policy_baseline/ and scripts/policy_baseline.py: break each guard one at a time and prove the tests notice.

It follows tests/mutation_check_msp.py: each mutant names the test that must be among the failures, so a guard cannot be "covered" by an unrelated test that happens to break. It needs no
database and no Docker and runs only the target's own test files.

THIS EDITS THE SOURCE FILES IN PLACE. It writes each mutation into the real file, runs the tests, and writes the original bytes back. Run it in a COPY of the repository, never in a tree a sync might
commit: a killed process can leave a weakened guard in the source, and `git diff` is how to check. A normal exit, Ctrl-C and SIGTERM all restore the files first.

    python tests/mutation_check_policy_baseline.py --check-targets      only confirm every guard finds its text exactly once
    python tests/mutation_check_policy_baseline.py --only graph         one target (baseline, graph, report, cli)
    python tests/mutation_check_policy_baseline.py --match top,cap      only the guards whose name holds a word
    python tests/mutation_check_policy_baseline.py                      every guard
"""
from __future__ import annotations

import argparse
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PB = ROOT / "app" / "policy_baseline"
BASELINE_TIMEOUT_SECONDS = 300
MUTANT_TIMEOUT_SECONDS = 240

#: name -> (source file, the test files that guard it). Only files that exist are run.
TARGETS = {
    "baseline": (PB / "baseline.py", ["tests/test_policy_baseline.py"]),
    "graph": (PB / "graph.py", ["tests/test_policy_graph_client.py"]),
    "report": (PB / "report.py", ["tests/test_policy_baseline_cli.py"]),
    "cli": (ROOT / "scripts" / "policy_baseline.py", ["tests/test_policy_baseline_cli.py"]),
}


def venv_python() -> Path:
    rel = ("Scripts", "python.exe") if os.name == "nt" else ("bin", "python")
    candidate = ROOT.joinpath(".venv", *rel)
    return candidate if candidate.exists() else Path(sys.executable)


PY = venv_python()

# (target, name, [(old, new), ...], test-name fragments of which at least one must be among the failures, why)
MUTATIONS: list[tuple] = []


def mutations(target: str, rows: list[tuple]) -> None:
    for name, edits, expected, why in rows:
        MUTATIONS.append((target, name, edits, expected, why))


# ---------------------------------------------------------------------- the baseline file and the comparison
mutations("baseline", [
    ("unknown baseline key accepted", [('    if unknown:\n        raise BaselineError("unknown baseline key(s)', '    if False:\n        raise BaselineError("unknown baseline key(s)')], ["wrong_is_refused"], "a typo in the baseline must stop the run"),
    ("baseline version not checked", [('if data.get("version") != 1:', "if False:")], ["wrong_is_refused"], "a file of another version must not be read as this one"),
    ("unknown item accepted", [("if item not in CA_ITEMS:", "if False:")], ["wrong_is_refused"], "an item no check implements would silently check nothing"),
    ("item listed twice accepted", [("if len(set(items)) != len(items):", "if False:")], ["wrong_is_refused"], "a twice listed item is a copy and paste mistake"),
    ("admin roles not required", [('if "mfa_for_admins" in items and not admin_roles:', "if False:")], ["wrong_is_refused"], "MFA for admins means nothing without the roles"),
    ("break glass ids not required", [('if "break_glass_excluded" in items and not (users or groups):', "if False:")], ["wrong_is_refused"], "the check would pass for any policy with nobody to protect"),
    ("duplicate id accepted", [("if len(set(value)) != len(value):", "if False:")], ["wrong_is_refused"], "a repeated id is a mistake"),
    ("intune rule keys not checked", [('elif isinstance(rule, dict) and rule and set(rule) <= {"min", "max"} and all(', "elif isinstance(rule, dict) and rule and all(")], ["wrong_is_refused"], "a misspelt bound would check nothing"),
    ("min above max accepted", [('if "min" in rule and "max" in rule and rule["min"] > rule["max"]:', "if False:")], ["wrong_is_refused"], "no value can meet min above max"),
    ("AND ignores a dead control", [("        return not (controls & dead)", "        return True")], ["algebra", "agree_with_trying"], "AND needs every control satisfiable"),
    ("OR passes with only dead controls", [("    return not controls or bool(controls - dead)", "    return True")], ["algebra", "agree_with_trying"], "OR needs one control that can be satisfied"),
    ("block treated as satisfiable", [('dead = unsatisfiable | {"block"}', "dead = unsatisfiable")], ["algebra", "agree_with_trying", "block"], "block is a control nobody can satisfy"),
    ("requires ignores whether the policy can pass at all", [("return can_pass(controls, operator, frozenset()) and not can_pass(controls, operator, needed)", "return not can_pass(controls, operator, needed)")], ["requires", "agree_with_trying"], "a blocking policy requires nothing"),
    ("block with OR still counts as blocking", [('return "block" in controls and not can_pass(controls, operator, frozenset())', 'return "block" in controls')], ["blocks", "agree_with_trying", "legacy"], "block beside another control with OR lets the user in"),
    ("authentication strength not read", [('if isinstance(strength, dict) and strength.get("requirementsSatisfied") == "mfa":', "if False:")], ["authentication_strength", "seeded"], "an MFA strength is MFA"),
    ("report-only counts as enforced", [('    return [] if state == "enabled" else ["state:%s" % state]', "    return []")], ["not_enforced", "seeded"], "a report-only policy enforces nothing"),
    ("extra excluded users not noticed", [('extra = [i for i in lists["eu"] if i not in b.break_glass_users and i not in b.allowed_users]', "extra = []")], ["exclusion_beyond", "seeded"], "an excluded user is a hole"),
    ("extra excluded groups not noticed", [('extra += [i for i in lists["eg"] if i not in b.break_glass_groups and i not in b.allowed_groups]', "pass")], ["seeded"], "an excluded group is a hole"),
    ("extra excluded roles not noticed", [('extra += [i for i in lists["er"] if i not in b.allowed_roles]', "pass")], ["seeded"], "an excluded role is a hole"),
    ("apps not required to be all", [('    return [] if "All" in lists["ia"] and not lists["ea"] else ["apps-not-all"]', "    return []")], ["admins_needs_every", "seeded"], "a policy on one app is not a baseline"),
    ("users not required to be all", [('    return [] if "All" in lists["iu"] else ["users-not-all"]', "    return []")], ["seeded"], "a policy for some users is not a baseline for everyone"),
    ("admin roles not checked for coverage", [('uncovered = sorted(r for r in b.admin_roles if not (r in lists["ir"] or ("All" in lists["iu"] and r not in lists["er"])))', "uncovered = []")], ["admins_needs_every", "all_users_policy_covers", "seeded"], "every admin role must be covered"),
    ("legacy needs only one client type", [("all(t in types for t in LEGACY_CLIENT_TYPES)", "any(t in types for t in LEGACY_CLIENT_TYPES)")], ["legacy_auth_block"], "both legacy client types must be blocked"),
    ("closest policy is the first listed", [('best = min(rows, key=lambda r: (len(r[1]), r[0]["id"]))', "best = rows[0]")], ["closest_policy", "seeded"], "the report must name the policy nearest the baseline"),
    ("report-only policy is checked for break glass", [('if p.get("state") != "enabled" or not controls:', "if not controls:")], ["break_glass_check_names", "seeded"], "Microsoft's page: report-only needs no exclusion"),
    ("break glass role scope ignored", [('\n                   or bool(set(lists["ir"]) & set(b.break_glass_roles)))', ")")], ["cannot_reach", "seeded"], "a policy on the admin role reaches the break glass accounts"),
    ("one break glass exclusion is enough", [(' and all(g in lists["eg"] for g in b.break_glass_groups)', ' or all(g in lists["eg"] for g in b.break_glass_groups)')], ["group_excluded_but_a_user", "seeded"], "every break glass account must be excluded"),
    ("compliance policy of another platform counts", [('candidates = [p for p in policies if p.get("@odata.type") == wanted]', "candidates = list(policies)")], ["another_platform", "seeded"], "an android policy is not a windows baseline"),
    ("unreadable answer judged as weak", [("    if all(all(name not in p or p[name] is None for name in rules) for p in candidates):", "    if False:")], ["unreadable", "seeded"], "no settings returned is not the same as wrong settings"),
    ("a number equal to true passes a boolean setting", [('return None if isinstance(value, bool) and value == rule["equals"] else', 'return None if value == rule["equals"] else')], ["intune_setting_below"], "1 is not true"),
    ("a boolean passes as a number", [("if isinstance(value, bool) or not isinstance(value, int):", "if not isinstance(value, int):")], ["boolean_is_not_a_number", "seeded"], "True is not a length"),
    ("the maximum is not enforced", [('if ("min" in rule and value < rule["min"]) or ("max" in rule and value > rule["max"]):', 'if ("min" in rule and value < rule["min"]):')], ["intune_setting_below", "seeded"], "an idle lock of an hour is not 15 minutes"),
    ("intune items reported when it was not read", [("    if compliance_policies is not None:", "    if True:")], ["skipped_when"], "a tenant not read for Intune has no Intune findings"),
])

# ---------------------------------------------------------------------- the Graph reader
mutations("graph", [
    ("a refused token read as a broken answer", [("        if status in (401, 403):", "        if False:")], ["refused_token"], "a person must fix the consent, not a developer the parser"),
    ("429 not retried", [("        if status == 429:", "        if False:")], ["429", "seeded_worlds"], "a throttled call must wait and try again"),
    ("5xx not retried", [("RETRYABLE = {500, 502, 503, 504}", "RETRYABLE: set = set()")], ["keeps_failing", "seeded_worlds"], "a server error may pass"),
    ("next link host not checked", [("return origin == self._origin and parsed.path.startswith(", "return parsed.path.startswith(")], ["another_host"], "the token must never be sent to a host the answer names"),
    ("next link path prefix not checked", [(' and parsed.path.startswith("/v1.0/")', "")], ["another_path"], "the token must only go to the API"),
    ("next link dotdot not checked", [(' and ".." not in parsed.path', "")], ["another_path"], "a path that climbs is another endpoint"),
    ("same policy twice allowed", [('                if row["id"] in seen_ids:', "                if False:")], ["returned_twice", "loops_back"], "the same policy twice doubles a finding"),
    ("a repeated link allowed", [("            if link in seen_urls:", "            if False:")], ["given_again"], "a link that names itself would loop"),
    ("page limit removed", [("for _ in range(MAX_PAGES):", "for _ in range(10 ** 6):")], ["page_limit"], "a cursor that never ends needs a bound"),
    ("collection shape not checked", [('if not isinstance(body, dict) or not isinstance(body.get("value"), list):', "if False:")], ["documented_collection"], "an object where a list belongs is a changed answer"),
    ("policy without an id accepted", [('if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"]:', "if False:")], ["documented_collection"], "a policy with no id cannot be named in a report"),
    ("a cut body not refused", [("            except ValueError:\n                raise GraphBroken(\"Graph answered 200 with a body that is not JSON\") from None", "            except ZeroDivisionError:\n                raise GraphBroken(\"Graph answered 200 with a body that is not JSON\") from None")], ["documented_collection"], "a page cut short must not read as fewer policies"),
    ("link that is not a string followed", [("if not isinstance(link, str) or not self._follow_ok(link):", "if not self._follow_ok(link):")], ["not_a_string"], "a link must be a string"),
    ("bearer token sent in another scheme", [('"Authorization": "Bearer " + self._token()', '"Authorization": "Token " + self._token()')], ["bearer_token", "seeded_worlds"], "Graph reads Bearer"),
    ("top never sent", [('params = {"$top": str(self._page_size)} if self._page_size else None', "params = None")], ["top_is_sent"], "a page size asked for must reach Graph"),
    ("top sent to Intune", [("return await self._list(COMPLIANCE_POLICIES_PATH, None)", 'return await self._list(COMPLIANCE_POLICIES_PATH, {"$top": "100"})')], ["top_is_sent"], "the saved Intune page lists no query parameter"),
    ("host not checked", [("    if not loopback and parsed.hostname not in allowed_hosts:", "    if False:")], ["not_plain_graph", "national_cloud"], "a token must not go to a host nobody named"),
    ("http allowed to a real host", [('    if parsed.scheme != "https" and not (loopback and parsed.scheme == "http"):', "    if False:")], ["not_plain_graph"], "a token over plain http"),
    ("page size range not checked", [("if page_size is not None and not 1 <= page_size <= 999:", "if False:")], ["page_size_outside"], "$top is 1 to 999 on the saved page's endpoint"),
    ("path allowed in the base address", [(' or parsed.fragment or parsed.path.strip("/"):', " or parsed.fragment:")], ["not_plain_graph"], "the base address is a bare host"),
])

# ---------------------------------------------------------------------- the report and the command line
mutations("report", [
    ("a long throttle stops the whole run", [("    except (GraphRefused, GraphBroken, RateLimited) as exc:", "    except (GraphRefused, GraphBroken) as exc:")], ["long_wait"], "one throttled tenant must not hide the others"),
    ("an Intune refusal fails the tenant", [("            except GraphRefused as exc:\n                result.intune_skipped = str(exc)", "            except ZeroDivisionError as exc:\n                result.intune_skipped = str(exc)")], ["without_the_intune_permission"], "no Intune licence still leaves the Conditional Access report"),
    ("an unreadable tenant exits as drift", [("        return 3", "        return 1")], ["cannot_be_read"], "an unread tenant is not the same as drift"),
    ("the table drops the policy names", [('if f.policies and f.status != "ok"', "if False")], ["names_each_item_and_policy", "would_lock_out"], "a finding must name the policy to fix"),
])
mutations("cli", [
    ("a missing token variable not noticed", [('    missing = [r["token_env"] for r in rows if not os.environ.get(r["token_env"])]', "    missing = []")], ["missing_token_variable"], "a missing token must stop the run before any call"),
    ("allow-host ignored", [("hosts = DEFAULT_HOSTS | frozenset(args.allow_host)", "hosts = DEFAULT_HOSTS")], ["allow_host_reaches"], "a national cloud host must be allowable by name"),
    ("a host that is not graph accepted until the first call", [('            checked_origin(r["graph_url"], hosts)', "            pass")], ["host_that_is_not_graph"], "a bad address must stop the run before any call"),
    ("a tenant listed twice accepted", [('        if row["name"] in names:', "        if False:")], ["listed_twice"], "two tenants of one name would share a report line"),
    ("page size not passed", [("page_size=args.page_size)", "page_size=None)")], ["page_size_reaches"], "--page-size must reach the request"),
])


def _clean_bytecode() -> None:
    for cache in ROOT.joinpath("app").rglob("__pycache__"):
        shutil.rmtree(cache, ignore_errors=True)


def suites_of(target: str) -> list[str]:
    return [s for s in TARGETS[target][1] if (ROOT / s).exists()]


def run_suite(target: str, timeout: int = MUTANT_TIMEOUT_SECONDS, stop_first: bool = True):
    """Returns (all_green, failed test names), or (None, []) when the run hung."""
    _clean_bytecode()
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    cmd = [str(PY), "-B", "-m", "pytest", *suites_of(target), "-q", "--tb=no", "-rf", "-p", "no:cacheprovider"] + (["-x"] if stop_first else [])
    try:
        r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return None, []
    failed = [line.split(" ", 1)[1] for line in r.stdout.splitlines() if line.startswith("FAILED ")]
    return r.returncode == 0, failed


def missing_targets(only: str | None = None) -> list[str]:
    """Guards whose old text is gone from its file, or that change nothing. Such a guard proves nothing."""
    texts: dict[str, str] = {}
    problems = []
    for target, name, edits, *_ in MUTATIONS:
        if only and target != only:
            continue
        path = TARGETS[target][0]
        if target not in texts:
            if not path.exists():
                problems.append(f"{name}: {path.name} does not exist")
                continue
            texts[target] = path.read_text(encoding="utf-8").replace("\r\n", "\n")
        for old, new in edits:
            if texts[target].count(old) != 1:
                problems.append(f"{name}: its target text appears {texts[target].count(old)} times in {path.name}, it must appear once")
            elif old == new:
                problems.append(f"{name}: the mutation changes nothing")
    return problems


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
    parser.add_argument("--check-targets", action="store_true", help="only check that every guard finds its target text, edit nothing")
    parser.add_argument("--match", help="comma separated words; only guards whose name holds one run")
    parser.add_argument("--only", choices=sorted(TARGETS), help="only the guards of one target")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    problems = missing_targets(args.only)
    if problems:
        print("update this file before mutating:\n  " + "\n  ".join(problems))
        return 1
    chosen = [m for m in MUTATIONS if not args.only or m[0] == args.only]
    if args.check_targets:
        print(f"all {len(chosen)} guards find their target")
        return 0

    match = args.match.split(",") if args.match else None
    used = sorted({m[0] for m in chosen})
    originals = {t: TARGETS[t][0].read_bytes() for t in used}

    def _terminate(signum, frame):
        raise SystemExit(128 + signum)

    try:
        signal.signal(signal.SIGTERM, _terminate)
    except ValueError:
        pass

    killed = survived = wrong_test = 0
    try:
        for target in used:
            green, _ = run_suite(target, BASELINE_TIMEOUT_SECONDS)
            if green is not True:
                print(f"baseline suite for {TARGETS[target][0].name} is RED or hung, fix that before mutating")
                return 1
        print("baseline: green")
        ran = 0
        for target, name, edits, expected, why in chosen:
            if match and not any(word in name for word in match):
                continue
            ran += 1
            path = TARGETS[target][0]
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
                path.write_bytes(mutated.encode("utf-8"))
                green, failed = run_suite(target, stop_first=False)
            finally:
                path.write_bytes(original)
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
        for target in used:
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
        for target, original in originals.items():
            path = TARGETS[target][0]
            if path.read_bytes() != original:
                path.write_bytes(original)


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    sys.exit(main())
