# LIFESPAN: permanent (the repo's own mutation check for the first party event collector, run by hand and in the saved output)
"""Mutation control for the event collector: break one guard at a time and require a test it NAMES to go red.

It follows tests/mutation_check_sms.py. It needs Postgres (ANALYTICS_TEST_DSN, default the compose one on 5433, a scratch database: the suites drop and recreate the public schema) and
runs tests/test_events_model.py, tests/test_events_analysis.py and tests/test_events_api_db.py. A run in which any test is skipped is refused, because a skipped database suite reads as green.

THIS EDITS app/events/*.py, app/api/events.py, app/api/auth.py AND migrations/032_tracked_events.sql IN PLACE. It writes each mutation into the real file, runs the tests, and writes the
original bytes back. Run it in a COPY of the repository, never in a tree a sync might commit: a killed process can leave a weakened guard in the source, and `git diff` is how to check.
A normal exit, Ctrl-C and SIGTERM all restore the files first.

    python tests/mutation_check_events.py --check-targets      only confirm every guard finds its text, once
    python tests/mutation_check_events.py --match channel      only the guards whose name holds a word
    python tests/mutation_check_events.py                      every guard

An argument it does not know is refused with exit 2, and nothing is edited.
"""
from __future__ import annotations

import argparse
import os
import re
import signal
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODEL = ROOT / "app" / "events" / "model.py"
ANALYSIS = ROOT / "app" / "events" / "analysis.py"
ROUTE = ROOT / "app" / "api" / "events.py"
AUTH = ROOT / "app" / "api" / "auth.py"
MIGRATION = ROOT / "migrations" / "032_tracked_events.sql"
SUITES = ["tests/test_events_model.py", "tests/test_events_analysis.py", "tests/test_events_api_db.py"]
BASELINE_TIMEOUT_SECONDS = 300
MUTANT_TIMEOUT_SECONDS = 240


def venv_python() -> Path:
    rel = ("Scripts", "python.exe") if os.name == "nt" else ("bin", "python")
    candidate = ROOT.joinpath(".venv", *rel)
    return candidate if candidate.exists() else Path(sys.executable)


PY = venv_python()

# (name, file, old text, new text, test-name fragments of which at least one must fail, why it matters)
MUTATIONS = [
    # -- what the collector refuses
    ("a wrong device clock is not corrected", MODEL, "return gap if abs(gap) > MAX_FUTURE else timedelta(0)", "return timedelta(0)", ["clock_is_wrong"], "a fast phone would lose every sale"),
    ("event time may be in the future", MODEL, "    if occurred_at > now + MAX_FUTURE:", "    if False:", ["event_time_must_be_near"], "a wrong clock would put a purchase in the wrong week"),
    ("event time may be very old", MODEL, "    if occurred_at < now - MAX_AGE:", "    if False:", ["event_time_must_be_near"], "a stale browser would rewrite history"),
    ("personal data property accepted", MODEL, "        if isinstance(key, str) and is_pii_key(key):", "        if False:", ["looks_like_personal_data"], "a form value that leaked into a property would be stored"),
    ("query string kept on the path", MODEL, '    path = path.split("#", 1)[0].split("?", 1)[0]', '    path = path.split("#", 1)[0]', ["query_string_and_fragment"], "a URL with a token in it would be stored"),
    ("click id without its kind accepted", MODEL, "    if (click_kind is None) != (click_id is None):", "    if False:", ["click_id_needs_its_kind"], "a half touch would reach the table's check and fail the whole insert"),
    ("a boolean is a value", MODEL, "        if isinstance(value_minor, bool) or not isinstance(value_minor, int) or value_minor < 0", "        if not isinstance(value_minor, int) or value_minor < 0", ["money_is_whole"], "true would be stored as one cent"),
    ("repeated event id inside a batch", MODEL, "            if event.event_id in seen:", "            if False:", ["repeated_event_id"], "the insert would count the second one as a duplicate of the first and report it as stored"),
    ("a batch of any size", MODEL, "MAX_EVENTS = 50", "MAX_EVENTS = 5000", ["size_limits"], "one request could carry the whole table"),
    ("gclid is not paid search", MODEL, '    if click_id_kind in ("gclid", "msclkid"):', '    if click_id_kind in ("msclkid",):', ["channel_rules"], "Google ad clicks would be read as organic or direct"),
    ("fbclid is paid search", MODEL, '    if click_id_kind in ("fbclid", "ttclid"):\n        return "paid_social"', '    if click_id_kind in ("fbclid", "ttclid"):\n        return "paid_search"', ["channel_rules"], "social ad spend would be credited to search"),
    # -- the credit
    ("remainder goes to the last touch", ANALYSIS, "key=lambda i: (-(total * weights[i] % whole), i))", "key=lambda i: (-(total * weights[i] % whole), -i))", ["split_minor_worked"], "the credit would stop being deterministic in its tie"),
    ("remainder is dropped", ANALYSIS, "    for i in order[:left]:", "    for i in order[:0]:", ["adds_up", "split_minor"], "the credits would not add up to the conversion"),
    ("direct counted beside a real touch", ANALYSIS, '    if any(t.channel != "direct" for t in inside):', "    if False:", ["direct_is_set_aside"], "every returning customer would be credited to direct"),
    ("the window is exclusive", ANALYSIS, "conversion_at - t.at <= timedelta(days=window_days)", "conversion_at - t.at < timedelta(days=window_days)", ["window_is_thirty_days"], "a touch exactly thirty days back would be lost"),
    ("a touch after the conversion counts", ANALYSIS, "[t for t in found if t.at <= conversion_at and conversion_at - t.at", "[t for t in found if conversion_at - t.at", ["nothing_after_the_conversion", "window_is_thirty_days"], "a later ad would be credited with an earlier sale"),
    ("last touch takes the first", ANALYSIS, "        return {inside[-1].channel: value_minor}", "        return {inside[0].channel: value_minor}", ["three_models"], "last touch would equal first touch"),
    ("conversions counted once per channel share", ANALYSIS, "            best = min(shares.items(), key=lambda kv: (-kv[1], kv[0]))[0]", "            best = sorted(shares)[-1]", ["largest_share"], "the count of conversions would follow the alphabet, not the credit"),
    # -- people, funnel, churn
    ("an event's own user is overridden by its browser", ANALYSIS, '        people["user:" + row.user_id if row.user_id else mapping.get(row.anonymous_id) or "anon:" + row.anonymous_id].append(row)',
     '        people[mapping.get(row.anonymous_id) or ("user:" + row.user_id if row.user_id else "anon:" + row.anonymous_id)].append(row)', ["shared_browser"], "a second user of a shared computer would vanish into the first"),
    ("a thirty minute gap is not a new visit", ANALYSIS, "and row.occurred_at - previous.occurred_at < SESSION_GAP)", "and row.occurred_at - previous.occurred_at <= SESSION_GAP)", ["session_gap_is_thirty"], "the boundary of a visit would move"),
    ("funnel window ignored", ANALYSIS, " and row.occurred_at - start <= window and", " and", ["funnel_counts_people"], "a signup a month after the visit would count as converted"),
    ("funnel counts only the first start", ANALYSIS, "            if row.name == steps[0]:\n", "            if row.name == steps[0] and began[0] is None:\n", ["comes_back_after_the_window"], "a buyer who returned would count as never converting"),
    ("churn counts one visit people", ANALYSIS, "        if len({e.occurred_at.date() for e in events}) < min_active_days:", "        if False:", ["churn_counts_returning"], "one visit would count as a customer who left"),
    ("churn looks past the date asked", ANALYSIS, "        events = [e for e in events if e.occurred_at <= as_of]", "        events = list(events)", ["churn_ignores_events_after"], "a report for last month would use this month's activity"),
    ("revenue per person truncates", ANALYSIS, '"per_person_minor": (2 * v + people[c]) // (2 * people[c])}', '"per_person_minor": v // people[c]}', ["revenue_per_person"], "halves would round down"),
    # -- the route
    ("a viewer may send events", ROUTE, '    if not principal.may("write:events"):', "    if False:", ["viewer_key_may_not_send"], "any read only login could write"),
    ("an all-rejected batch is a 200", ROUTE, "status_code=422 if not result.accepted else 200", "status_code=200", ["only_bad_events"], "the SDK would retry a batch that can never be accepted"),
    ("a duplicate is counted as stored", ROUTE, "            stored += 1 if row else 0", "            stored += 1", ["counted_once"], "the answer would claim events the table already held"),
    ("any origin is answered", ROUTE, "    if origin and origin in allowed:", "    if origin:", ["cors_answers_only"], "any page could read the collector's answers"),
    ("any report window is allowed", ROUTE, "    if days not in ALLOWED_WINDOWS:", "    if False:", ["check_their_inputs"], "one request could read the whole table"),
    ("the write key may read", AUTH, '    Role.COLLECTOR: frozenset({"write:events"}),', '    Role.COLLECTOR: frozenset({"write:events", "read:events"}),', ["write_key_reads_nothing"], "a key printed in page source would read the reports"),
    # -- the table
    ("row level security not forced", MIGRATION, "alter table tracked_event force row level security;", "", ["row_level_security_invariant"], "the table owner would see every tenant"),
    ("the request role may update and delete", MIGRATION, "grant select, insert on tracked_event to app_request;", "grant select, insert, update, delete on tracked_event to app_request;", ["neither_change_nor_delete"], "events could be rewritten"),
    ("a currency may float without a value", MIGRATION, "    constraint tracked_event_currency_iff_value check ((value_minor is null) = (currency is null)),\n", "", ["enforces_its_own_shape"], "a value with no currency could be stored"),
    ("the collector role is not allowed", MIGRATION, "role in ('viewer', 'operator', 'admin', 'collector')", "role in ('viewer', 'operator', 'admin')", ["new_key_role"], "no write key could be made"),
    ("event ids are global", MIGRATION, "    primary key (tenant_id, event_id),", "    primary key (event_id),", ["same_event_id"], "one tenant could block another's event"),
]


def run_suites(timeout: int) -> tuple[int, str]:
    proc = subprocess.run([str(PY), "-m", "pytest", *SUITES, "-q", "-p", "no:cacheprovider", "-rfEs"], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    return proc.returncode, proc.stdout + proc.stderr


def failed_names(output: str) -> list[str]:
    return re.findall(r"^(?:FAILED|ERROR) (\S+)", output, flags=re.M)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--check-targets", action="store_true")
    parser.add_argument("--match", default="")
    try:
        args = parser.parse_args()
    except SystemExit as exc:
        return 2 if exc.code else 0
    chosen = [m for m in MUTATIONS if args.match.lower() in m[0].lower()]
    originals = {m[1]: m[1].read_bytes() for m in chosen}
    for name, path, old, new, _, _ in chosen:
        text = originals[path].decode("utf-8")
        if text.count(old) != 1:
            print("TARGET NOT FOUND ONCE: %s (%s, found %d)" % (name, path.name, text.count(old)))
            return 2
    if args.check_targets:
        print("every one of %d guards finds its text once" % len(chosen))
        return 0

    def restore(*_):
        for path, data in originals.items():
            path.write_bytes(data)
        if _:
            sys.exit(130)

    signal.signal(signal.SIGTERM, restore)
    caught, alive = 0, []
    try:
        code, out = run_suites(BASELINE_TIMEOUT_SECONDS)
        if code != 0 or re.search(r"\d+ skipped", out):
            print("BASELINE IS NOT CLEAN (a failing or skipped test):\n" + out[-2000:])
            return 1
        print("baseline: " + out.strip().splitlines()[-1])
        for name, path, old, new, fragments, why in chosen:
            text = originals[path].decode("utf-8")
            path.write_bytes(text.replace(old, new, 1).encode("utf-8"))
            try:
                _, out = run_suites(MUTANT_TIMEOUT_SECONDS)
            finally:
                path.write_bytes(originals[path])
            named = [n for n in failed_names(out) if any(f in n for f in fragments)]
            skipped = re.search(r"\d+ skipped", out)
            if named and not skipped:
                caught += 1
                print("caught  %-52s by %s" % (name, named[0].split("::")[-1]))
            else:
                alive.append(name)
                print("ALIVE   %-52s (%s) failing tests: %s%s" % (name, why, [n.split("::")[-1] for n in failed_names(out)][:3], "  [a test skipped]" if skipped else ""))
    finally:
        restore()
    print("\n%d of %d deliberate breakages each turned a test red that names it" % (caught, len(chosen)))
    return 0 if not alive else 1


if __name__ == "__main__":
    import mutation_tree
    sys.exit(mutation_tree.run(main, __file__))
