# LIFESPAN: permanent (the breakage check for norway_leads, run in CI)
"""Breaks one rule at a time and requires the tests to go red for each.

THIS EDITS THE SOURCE FILES IN PLACE and writes the original bytes back on exit. Run it where no sync can commit a half-mutated file, and
check `git diff` afterwards.

    python norway_leads/tests/mutation_check.py
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
ROOT = PACKAGE.parent

# (name, file, old text, new text)
FAULTS = [
    ("landline prefix read as mobile", "normalize.py", 'MOBILE_FIRST_DIGITS = "49"', 'MOBILE_FIRST_DIGITS = "249"'),
    ("country code kept", "normalize.py", 'if text.startswith("+47"):', "if False:"),
    ("filler numbers accepted", "normalize.py", " or len(set(text)) == 1", ""),
    ("legal form stays in the name", "normalize.py", "while len(words) > 1 and words[-1] in LEGAL_SUFFIXES:", "while False:"),
    ("bankrupt kept", "records.py", '    ("konkurs", "bankrupt"),\n', ""),
    ("winding up kept", "records.py", '    ("underAvvikling", "winding_up"),\n', ""),
    ("dissolved kept", "records.py", '    ("slettedato", "dissolved"),\n', ""),
    ("forced dissolution kept", "records.py", '    ("underTvangsavviklingEllerTvangsopplosning", "forced_dissolution"),\n', ""),
    ("associations are leads", "records.py", 'BUSINESS_FORMS = frozenset({"AS", ', 'BUSINESS_FORMS = frozenset({"FLI", "AS", '),
    ("a website still lands in list B", "records.py", "if not trade and website:", "if False:"),
    ("old SN2007 roofing code", "trades.py", '"43.410": ("Takarbeid", "roofing"),', '"43.911": ("Takarbeid", "roofing"),'),
    ("trade tagged without the business naming it", "trades.py", "if pattern.search(text))", ")"),
    ("only the primary code counts", "trades.py", "matched = [code for code in codes if code in TRADE_CODES]",
     "matched = [code for code in codes[:1] if code in TRADE_CODES]"),
    ("phone alone merges two businesses", "dedupe.py", "if record.name_key and other.name_key == record.name_key), None)", "), None)"),
    ("weaker record kept", "dedupe.py", "ordered.sort(key=lambda record: record.strength, reverse=True)",
     "ordered.sort(key=lambda record: record.strength)"),
    ("shared phone not flagged", "dedupe.py", "            shared_phone[other].append(record.org_number)\n", ""),
    ("existing org number ignored", "dedupe.py", "if record.org_number in self.orgs:", "if False:"),
    ("existing disagreement merged", "dedupe.py", "if not row.org_number and phone_agrees and name_agrees:", "if True:"),
    ("same name not flagged", "dedupe.py", "            if other.org_number not in phone_matches:", "            if False:"),
    ("half a file accepted", "source.py", 'raise SourceError("the bulk file ends before the array does (truncated or damaged)")', "return"),
    ("short download accepted", "source.py", "if expected and part.stat().st_size != int(expected):", "if False:"),
    ("429 not retried", "source.py", "if status != 429 and status < 500:", "if status < 500:"),
    ("no backoff", "source.py", "wait = base_delay * 2 ** (attempt - 1)", "wait = base_delay"),
    ("missing from search means deleted", "source.py", "            if entity is None:\n", "            if True:\n"),
    ("feed restarts at the same id", "source.py", 'params["oppdateringsid"] = after_id + 1', 'params["oppdateringsid"] = after_id'),
    ("shrunken file accepted", "pipeline.py", "if kept < before / 2 and not force:", "if False:"),
    ("feed position not saved", "pipeline.py", '        store.put("feed", {"since": feed["since"], "last_id": last_id})\n', ""),
    ("deleted businesses stay", "pipeline.py", 'removed = {org for org, kind in latest.items() if kind in REMOVAL_EVENTS}',
     "removed = set()"),
    ("a bankrupt update stays", "pipeline.py", 'counts["removed"] += store.delete(entity["organisasjonsnummer"])', "pass"),
    ("website result lost on reload", "store.py", "AND o.website_status NOT IN ('not checked', 'registered')", "AND 0"),
    ("renamed business keeps its old site", "store.py", "AND o.name_key = records_new.name_key ", ""),
    ("duplicates exported", "report.py", "list = ? AND duplicate_of = '' ORDER BY", "list = ? ORDER BY"),
    ("formula left live", "report.py", 'return "\'" + value', "return value"),
    ("page without proof accepted", "websites.py", '        return "", "", "no org number or company name on the page"',
     '        return final, "page loads", ""'),
    ("one word name proves", "websites.py", "if len(words) < 2 or", "if len(words) < 1 or"),
    ("robots ignored", "websites.py", "return rules is not None and rules.can_fetch(USER_AGENT, url)", "return True"),
    ("directory accepted", "websites.py", 'if _listed(urlsplit(url).hostname or ""):', "if False:"),
    ("a trickling page is read for ever", "websites.py", "if self.clock() - begun > MAX_SECONDS:", "if False:"),
    ("no pause between requests", "websites.py", "                self.sleep(wait)\n", "                pass\n"),
    ("alert leaks the webhook", "alerts.py", 'log.error("the alert webhook failed (%s)", type(error).__name__)',
     'log.error("the alert webhook failed (%s) %s", type(error).__name__, webhook)'),
]


def run_suite() -> int:
    return subprocess.run([sys.executable, "-B", "-m", "pytest", str(PACKAGE / "tests"), "-q", "-x", "-p", "no:cacheprovider"], cwd=ROOT,
                          capture_output=True, timeout=300).returncode


def main() -> int:
    originals = {name: (PACKAGE / name).read_bytes() for name in {fault[1] for fault in FAULTS}}
    texts = {name: data.decode("utf-8").replace("\r\n", "\n") for name, data in originals.items()}
    missing = [name for name, file, old, _ in FAULTS if texts[file].count(old) != 1]
    if missing:
        print("faults whose text was not found exactly once:", missing)
        return 2
    if "--check-targets" in sys.argv:
        print(f"all {len(FAULTS)} fault targets are present")
        return 0
    if run_suite() != 0:
        print("the tests do not pass before any fault is made")
        return 2
    survived = []
    for name, file, old, new in FAULTS:
        try:
            (PACKAGE / file).write_bytes(texts[file].replace(old, new).encode("utf-8"))
            caught = run_suite() == 1
        finally:
            (PACKAGE / file).write_bytes(originals[file])
        print(f"{'caught  ' if caught else 'SURVIVED'}  {name}", flush=True)
        if not caught:
            survived.append(name)
    print(f"{len(FAULTS) - len(survived)} of {len(FAULTS)} faults caught")
    return 1 if survived else 0


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT / "tests"))
    import mutation_tree
    sys.exit(mutation_tree.run(main, __file__, ROOT))
