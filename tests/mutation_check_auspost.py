# LIFESPAN: permanent (the repo's own breakage check for app/orchestration/auspost.py)
"""Break one guard of app/orchestration/auspost.py at a time and require tests/test_auspost_client.py to go red.

It edits the file in place and writes the original bytes back, so run it where a killed process cannot leave a weakened guard in a commit.

    python tests/mutation_check_auspost.py
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "app" / "orchestration" / "auspost.py"

MUTANTS = {
    "postcode shape": ('len(code) == 4 and code.isascii() and code.isdigit()', 'True'),
    "positive sizes": ('if not 0 < value < float("inf"):', 'if False:'),
    "negative price": ('or amount < 0 or', 'or'),
    "fraction of a cent": (' or amount != amount.to_integral_value()', ''),
    "non JSON reply": ('raise MalformedReply("the answer is not JSON: %r" % response.text[:80]) from exc', 'return []'),
    "missing top key": ('if not isinstance(body, dict) or key not in body:', 'if False:'),
    "service without a code": ('if not isinstance(entry.get("code"), str) or not isinstance(entry.get("name"), str):', 'if False:'),
    "price result without a service": ('or not isinstance(result.get("service"), str):', ':'),
    "ten id chunks": ('MAX_TRACKING_IDS = 10', 'MAX_TRACKING_IDS = 11'),
    "duplicate ids": ('list(dict.fromkeys(i.strip() for i in tracking_ids if i and i.strip()))', '[i.strip() for i in tracking_ids if i and i.strip()]'),
    "left out id": ('("NOT_RETURNED", "the answer had no entry for this id")', '("", "")'),
    "per id errors": ('str(e.get("code", ""))', '""'),
    "account number header": ('{"account-number": account_number}', '{}'),
    "minute wait on 429": ('default_wait=self._window, ', ''),
    "bounded retries": ('max_retries=self._max_retries', 'max_retries=4'),
    "consignment wins": ('if isinstance(entry.get("consignment"), dict) else []', 'if False else []'),
    "empty result": ('if not errors and status is None and not events:', 'if False:'),
    "event without a date": ('or not isinstance(event.get("date"), str):', ':'),
}


def check_targets() -> int:
    text = TARGET.read_bytes().decode("utf-8").replace("\r\n", "\n")
    missing = [name for name, (old, _) in MUTANTS.items() if text.count(old) != 1]
    total = len(MUTANTS)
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
    text = original.decode("utf-8")
    missing = [name for name, (old, _) in MUTANTS.items() if text.count(old) != 1]
    if missing:
        print("guards whose text is not found exactly once: " + ", ".join(missing))
        return 1
    survived = []
    try:
        for name, (old, new) in MUTANTS.items():
            TARGET.write_bytes(text.replace(old, new).encode("utf-8"))
            run = subprocess.run([sys.executable, "-m", "pytest", "tests/test_auspost_client.py", "-q", "-x", "-p", "no:cacheprovider"], cwd=ROOT,
                                 env={**__import__("os").environ, "PYTHONDONTWRITEBYTECODE": "1"}, capture_output=True, timeout=300)
            print("%-32s %s" % (name, "caught" if run.returncode == 1 else "SURVIVED (pytest exit %d)" % run.returncode), flush=True)
            if run.returncode != 1:
                survived.append(name)
    finally:
        TARGET.write_bytes(original)
    print("%d of %d breakages caught" % (len(MUTANTS) - len(survived), len(MUTANTS)))
    return 1 if survived else 0


if __name__ == "__main__":
    import mutation_tree
    sys.exit(mutation_tree.run(main, __file__))
