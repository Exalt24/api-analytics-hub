# LIFESPAN: permanent (the repo's own breakage check for app/gmail.py and app/session_confirm.py)
"""Break one guard at a time and require tests/test_gmail.py or tests/test_session_confirm.py to go red.

It edits each file in place and writes the original bytes back, so run it where a killed process cannot leave a weakened guard in a commit.

    python tests/mutation_check_session_confirm.py
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

MUTANTS = {
    "app/gmail.py": {
        "no resend after a lost answer": ("                if sending:\n", "                if False:\n"),
        "no resend after a 5xx": ("if status >= 500 and sending:", "if False:"),
        "one refresh after 401": ("if status == 401 and not refreshed:", "if status == 401:\n                self._token = ''\n            if status == 401 and attempt > 99:"),
        "403 rate reasons only": ("(status == 403 and reason in RATE_REASONS)", "status == 403"),
        "bounded retries": ("if attempt >= self.max_retries:", "if attempt >= 8:"),
        "one recipient": ("or not _ADDRESS.fullmatch(to):", ":"),
        "one line subject": (' or "\\r" in subject or "\\n" in subject', ""),
        "replies exclude sent": ('if "SENT" not in m.labels', "if True"),
        "id shape": ("or not _ID.fullmatch(value):", ":"),
    },
    "app/session_confirm.py": {
        "no second send for one session": ("        existing = self.get(session_id)\n        if existing:", "        existing = None\n        if existing:"),
        "changed details refused": ("!= (phone, email, starts):", "!= (existing[\"phone\"], existing[\"email\"], existing[\"starts\"]):"),
        "replayed message": ("if not self._db.execute(\"insert or ignore into answered values (?)\", (message_sid,)).rowcount:", "if False:"),
        "only pending changes": ("select id from sessions where phone = ? and status = 'pending'", "select id from sessions where phone = ?"),
        "one pending per number": ("create unique index if not exists", "create index if not exists"),
        "bad signature stops": ("if result.status != 200 or", "if"),
        "forget when nothing went": ('by_text in ("failed", "opted_out") and by_mail == "failed"', "False"),
        "bearer token": ('return hmac.compare_digest(given, f"Bearer {service_token}".encode())', "return True"),
    },
}


def check_targets() -> int:
    missing = [label for name, mutants in MUTANTS.items() for label, (old, _) in mutants.items()
               if (ROOT / name).read_bytes().decode("utf-8").replace("\r\n", "\n").count(old) != 1]
    total = sum(len(mutants) for mutants in MUTANTS.values())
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
    total, survived = 0, []
    for name, mutants in MUTANTS.items():
        target = ROOT / name
        original = target.read_bytes()
        text = original.decode("utf-8").replace("\r\n", "\n")
        missing = [label for label, (old, _) in mutants.items() if text.count(old) != 1]
        if missing:
            print("guards whose text is not found exactly once: " + ", ".join(missing))
            return 1
        try:
            for label, (old, new) in mutants.items():
                total += 1
                target.write_bytes(text.replace(old, new).encode("utf-8"))
                run = subprocess.run([sys.executable, "-m", "pytest", "tests/test_gmail.py", "tests/test_session_confirm.py", "-q", "-x", "-p", "no:cacheprovider"], cwd=ROOT,
                                     env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}, capture_output=True, timeout=300)
                print("%-32s %s" % (label, "caught" if run.returncode == 1 else "SURVIVED (pytest exit %d)" % run.returncode), flush=True)
                if run.returncode != 1:
                    survived.append(label)
        finally:
            target.write_bytes(original)
    print("%d of %d breakages caught" % (total - len(survived), total))
    return 1 if survived else 0


if __name__ == "__main__":
    import mutation_tree
    sys.exit(mutation_tree.run(main, __file__))
