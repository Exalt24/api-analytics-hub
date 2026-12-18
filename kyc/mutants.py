"""Mutation check: break one guard at a time and require the suite to fail.

    python mutants.py            # runs every mutant, exit 1 if any survives
"""
from __future__ import annotations

import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).parent

MUTANTS = [
    ("signing.py", 'str(ts).encode() + method.upper().encode()', 'method.upper().encode() + str(ts).encode()', "signature: method before timestamp"),
    ("signing.py", 'method.upper().encode() + path.encode() + body', 'method.upper().encode() + path.encode()', "signature: body left out"),
    ("signing.py", 'method.upper().encode()', 'method.encode()', "signature: method not upper cased"),
    ("signing.py", 'return hmac.compare_digest(expected, digest.strip().lower())', 'return True', "digest: any digest accepted"),
    ("signing.py", 'if alg == "HMAC_SHA1_HEX" and not allow_sha1:', 'if False:', "digest: sha1 always accepted"),
    ("signing.py", 'if not digest or not alg or alg not in DIGESTS:', 'if not digest or not alg:', "digest: unknown algorithm not refused"),
    ("client.py", 'if status == 429 or status >= 500:', 'if status >= 400:', "client: retries every 4xx"),
    ("client.py", 'if status == 429 or status >= 500:', 'if status >= 501:', "client: 429 and 500 not retried"),
    ("client.py", '            ts = int(self.clock())\n', '            ts = getattr(self, "_ts0", None) or int(self.clock())\n            self._ts0 = ts\n', "client: first signature reused"),
    ("client.py", 'return self.get_applicant_by_external_id(external_user_id), False', 'raise SumsubError(status, raw.decode("utf-8", "replace"))', "client: 409 raises instead of lookup"),
    ("client.py", '"/resources/applicants?levelName=" + urllib.parse.quote(level_name, safe="")', '"/resources/applicants?levelName=" + level_name', "client: level name not quoted"),
    ("client.py", 'if not _ID.fullmatch(value or ""):', 'if False:', "client: ids not checked"),
    ("webhook.py", 'if payload.get("testMode") is True:', 'if False:', "receiver: test events applied"),
    ("webhook.py", 'if payload.get("sandboxMode") is True and not self.accept_sandbox:', 'if False:', "receiver: sandbox events applied"),
    ("webhook.py", 'return 500, "store failure"', 'return 200, "store failure"', "receiver: store failure answers 200"),
    ("webhook.py", 'return 401, "bad signature"', 'return 400, "bad signature"', "receiver: bad signature answers a retryable code"),
    ("webhook.py", 'self.store.dead_letter(f"unreadable: {type(exc).__name__}", raw)', 'pass', "receiver: unreadable body not kept as a dead letter"),
    ("webhook.py", 'return "pending", None, None\n        if answer == "GREEN"', 'return "pending", None, None\n        if False and answer == "GREEN"', "receiver: GREEN not approved"),
    ("webhook.py", 'if result.get("reviewRejectType") == "FINAL":', 'if result.get("reviewRejectType") == "RETRY":', "receiver: FINAL and RETRY swapped"),
    ("webhook.py", 'if payload["reviewStatus"] != "completed":', 'if False:', "receiver: answer applied before completed"),
    ("webhook.py", "key = f\"{wtype}|{applicant_id}|{payload.get('correlationId', '')}|{created}\"", "key = f\"{wtype}|{applicant_id}|{id(raw)}\"", "receiver: delivery key unstable, duplicates applied"),
    ("store.py", 'elif event_ms < row["event_ms"]:', 'elif False:', "store: stale event overwrites a newer one"),
    ("store.py", '                    self.db.execute("rollback")\n                    return "duplicate"', '                    self.db.execute("commit")\n                    return "applied"', "store: duplicate reported as applied"),
    ("store.py", 'if self.db.execute("select 1 from deliveries where key=?", (key,)).fetchone():', 'if False:', "store: duplicate key not looked up first"),
    ("store.py", '            except BaseException:\n                self.db.execute("rollback")\n                raise', '            except BaseException:\n                self.db.execute("commit")\n                raise', "store: failed delivery stays claimed"),
]


def run_suite() -> bool:
    r = subprocess.run([sys.executable, "-m", "pytest", "-x", "-q", "-p", "no:cacheprovider"], cwd=ROOT,
                       capture_output=True, text=True)
    return r.returncode == 0


def main() -> int:
    assert run_suite(), "the suite must pass before it is mutated"
    survivors = []
    for fname, old, new, name in MUTANTS:
        path = ROOT / "sumsubkit" / fname
        text = path.read_text(encoding="utf-8")
        if text.count(old) != 1:
            print(f"BAD MUTANT (pattern found {text.count(old)} times): {name}")
            return 2
        try:
            path.write_text(text.replace(old, new), encoding="utf-8")
            caught = not run_suite()
        finally:
            path.write_text(text, encoding="utf-8")
        print(("caught   " if caught else "SURVIVED ") + name)
        if not caught:
            survivors.append(name)
    print(f"{len(MUTANTS) - len(survivors)} of {len(MUTANTS)} breakages caught")
    return 1 if survivors else 0


if __name__ == "__main__":
    sys.exit(main())
