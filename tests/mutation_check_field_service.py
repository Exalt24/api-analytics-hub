# LIFESPAN: permanent (the mutation check that proves the field service client tests fail when a guard breaks)
"""Breaks the ServiceM8 and ServiceTitan clients one guard at a time and requires tests/test_field_service_clients.py to turn red.

    python tests/mutation_check_field_service.py

It edits the two source files in place and puts each one back in a `finally`, so run it on a clean checkout (git status shows any leftover). Exit 0 only if every mutant is caught.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
M8 = ROOT / "app/orchestration/servicem8.py"
ST = ROOT / "app/orchestration/servicetitan.py"
TX = ROOT / "app/orchestration/textract.py"

MUTANTS: list[tuple[str, Path, str, str]] = [
    ("sm8 sends the key in the wrong header", M8, '{"X-API-Key": self._api_key}', '{"X-Key": self._api_key}'),
    ("sm8 starts the cursor at 0", M8, 'cursor = "-1"', 'cursor = "0"'),
    ("sm8 ignores the next cursor", M8, 'cursor = nxt', 'cursor = "-1"'),
    ("sm8 drops the filter", M8, 'params["$filter"] = filter', 'pass'),
    ("sm8 never refreshes", M8, "if attempt == 2 or self._api_key is not None:", "if True:"),
    ("sm8 refreshes with the wrong grant", M8, '"grant_type": "refresh_token"', '"grant_type": "authorization_code"'),
    ("sm8 allows any operator", M8, 'if operator not in OPERATORS:', 'if False:'),
    ("sm8 loops on a repeated cursor", M8, "if nxt in seen_cursors:", "if False:"),
    ("sm8 resends a create after a lost answer", M8, 'response = self._send("POST", "/api_1.0/%s.json" % name, json=record)',
     'response = self._send("POST", "/api_1.0/%s.json" % name, json=record, idempotent=True)'),
    ("st drops the app key header", ST, '"ST-App-Key": self._app_key', '"X-App": self._app_key'),
    ("st asks for a token per page", ST, "if self._token is None:\n                self._fetch_token()", "self._fetch_token()"),
    ("st never refetches a stale token", ST, "if attempt == 2:\n                    raise", "if True:\n                    raise"),
    ("st stops at the first page", ST, 'if not body["hasMore"]:\n                return', "return"),
    ("st ignores an empty page that says more", ST, 'if not body["data"]:\n                raise', 'if False:\n                raise'),
    ("st uses the wrong grant", ST, '"grant_type": "client_credentials"', '"grant_type": "password"'),
    ("textract signs for the wrong service", TX, 'SERVICE = "textract"', 'SERVICE = "s3"'),
    ("textract leaves the body out of the signature", TX, "hashlib.sha256(body).hexdigest()])", 'hashlib.sha256(b"").hexdigest()])'),
    ("textract does not retry a throttle", TX, "rate_limited=lambda r: r.status_code == 400 and any(t in r.text[:300] for t in THROTTLES))", "rate_limited=None)"),
    ("textract counts a repeated savings line", TX, "if amount == discount and discount != 0:", "if False:"),
    ("textract skips the arithmetic", TX, "if subtotal - discount + tax != total:", "if False:"),
    ("textract ignores low confidence", TX, "if kind in (\"SUBTOTAL\", \"DISCOUNT\", \"TAX\", \"TOTAL\") and confidence < min_confidence:", "if False:"),
]


def run_tests() -> bool:
    try:
        out = subprocess.run([sys.executable, "-m", "pytest", "tests/test_field_service_clients.py", "tests/test_textract_client.py", "-q", "-x", "-p", "no:cacheprovider"], cwd=ROOT,
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    except subprocess.TimeoutExpired:
        return False                       # a hung run is a red run: the mutant is caught, and the source is restored by the caller's finally
    return out.returncode == 0


def check_targets() -> int:
    missing = [label for label, path, old, _ in MUTANTS if path.read_text(encoding="utf-8").count(old) != 1]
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
    if not run_tests():
        print("the tests fail before any mutation")
        return 2
    caught = 0
    for label, path, old, new in MUTANTS:
        original = path.read_text(encoding="utf-8")
        if original.count(old) != 1:
            print("MUTANT NOT APPLICABLE (%d matches): %s" % (original.count(old), label))
            return 3
        try:
            path.write_text(original.replace(old, new), encoding="utf-8")
            survived = run_tests()
        finally:
            path.write_text(original, encoding="utf-8")
        print(("SURVIVED " if survived else "caught   ") + label)
        caught += 0 if survived else 1
    print("%d of %d caught" % (caught, len(MUTANTS)))
    return 0 if caught == len(MUTANTS) else 1


if __name__ == "__main__":
    import mutation_tree
    sys.exit(mutation_tree.run(main, __file__))
