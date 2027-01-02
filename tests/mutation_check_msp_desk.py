# LIFESPAN: permanent (the repo's own breakage check for the HaloPSA, Hudu and Yeastar clients, run in CI)
"""Breaks the HaloPSA, Hudu and Yeastar clients and their join one hand-made fault at a time and requires tests/test_msp_desk.py to go red for each.

The faults are in the signing in, the paging and the error handling first. THIS EDITS the files IN PLACE and writes the original bytes back after
each fault. Run it in a copy of the repository, never in a tree a sync might commit, and check `git diff` afterwards.

    python tests/mutation_check_msp_desk.py --check-targets      only confirm every fault finds its text
    python tests/mutation_check_msp_desk.py                      every fault
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SUITE = "tests/test_msp_desk.py"

# (name, file under app/msp, old text, new text)
FAULTS = [
    ("halo: wrong grant type", "halopsa.py", '"grant_type": "client_credentials"', '"grant_type": "password"'),
    ("halo: tenant not sent", "halopsa.py", 'params = {"tenant": self.tenant} if self.tenant else None', "params = None"),
    ("halo: refused credentials not an auth error", "halopsa.py", "if response.status_code != 200:\n            raise AuthExpired", "if False:\n            raise AuthExpired"),
    ("halo: expired token not renewed", "halopsa.py", "            if not fresh:\n                await self._sign_in()", "            pass"),
    ("halo: only the first page", "halopsa.py", "if not rows or len(found) >= total:", "if True:"),
    ("halo: paging not asked for", "halopsa.py", '"pageinate": "true"', '"pageinate": "false"'),
    ("halo: closed tickets asked for", "halopsa.py", '"open_only": "true"', '"open_only": "false"'),
    ("halo: stuck pages not noticed", "halopsa.py", "            if len(found) == before:\n                raise", "            if False:\n                raise"),
    ("halo: update without an id check", "halopsa.py", "if isinstance(value, bool) or not isinstance(value, int) or value < 1:", "if False:"),
    ("halo: empty update sent", "halopsa.py", "if len(change) == 1:", "if False:"),
    ("hudu: key in the wrong header", "hudu.py", '{"x-api-key": self._key.reveal()', '{"authorization": self._key.reveal()'),
    ("hudu: only the first page", "hudu.py", "found[whole(row.get(\"id\"), \"an id in %s\" % resource)] = row\n", "found[whole(row.get(\"id\"), \"an id in %s\" % resource)] = row\n            return list(found.values())\n"),
    ("hudu: rejected key not an auth error", "hudu.py", "if response.status_code == 401:", "if False:"),
    ("hudu: stuck pages not noticed", "hudu.py", "            if len(found) == before:\n                raise", "            if False:\n                raise"),
    ("hudu: another company's records accepted", "hudu.py", 'if any(row.get("company_id") != company_id for row in rows):', "if False:"),
    ("pbx: no user agent", "yeastar.py", 'USER_AGENT = "OpenAPI"', 'USER_AGENT = "python"'),
    ("pbx: secret sent under another name", "yeastar.py", '"password": self._secret.reveal()', '"secret": self._secret.reveal()'),
    ("pbx: errcode ignored", "yeastar.py", "            if code == 0:", "            if True:"),
    ("pbx: expired token not renewed", "yeastar.py", "            if not fresh:\n                await self._sign_in()", "            pass"),
    ("pbx: refused access not an auth error", "yeastar.py", "if code in _REFUSED:", "if False:"),
    ("pbx: only the first page", "yeastar.py", "if not rows or seen >= total:", "if True:"),
    ("pbx: since not applied", "yeastar.py", "if since is not None and call.at < since:", "if False:"),
    ("shared: rate limit wait ignored", "transport.py", 'return Retry(retry_after(response), "HTTP 429")', 'return Retry(None, "HTTP 429")'),
    ("shared: server error not retried", "transport.py", "if http >= 500:", "if False:"),
    ("shared: forbidden not an auth error", "transport.py", "if http == 403:", "if False:"),
    ("join: partial company name accepted", "desk.py", "if _same(c.name, name)]", "]"),
    ("join: first of two companies taken", "desk.py", "if len(matches) == 1:", "if matches:"),
    ("join: email case matters", "desk.py", "return left.strip().casefold() == right.strip().casefold()", "return left == right"),
    ("join: oldest call taken", "desk.py", "max(theirs, key=lambda c: c.at, default=None)", "min(theirs, key=lambda c: c.at, default=None)"),
]


def run_suite() -> int:
    return subprocess.run([sys.executable, "-B", "-m", "pytest", SUITE, "-q", "-x", "-p", "no:cacheprovider"], cwd=ROOT,
                          capture_output=True, timeout=180).returncode


def main() -> int:
    originals = {name: (ROOT / "app" / "msp" / name).read_bytes() for _, name, _, _ in FAULTS}
    texts = {name: raw.decode("utf-8").replace("\r\n", "\n") for name, raw in originals.items()}
    missing = [fault for fault, name, old, _ in FAULTS if texts[name].count(old) != 1]
    if missing:
        print("faults whose text was not found exactly once:", missing)
        return 2
    if "--check-targets" in sys.argv:
        print("every fault found its text")
        return 0
    if run_suite() != 0:
        print("the tests do not pass before any fault is made")
        return 2
    survived = []
    for fault, name, old, new in FAULTS:
        target = ROOT / "app" / "msp" / name
        try:
            target.write_bytes(texts[name].replace(old, new).encode("utf-8"))
            # pytest exit 1 is "tests failed"; a collection or syntax error (2 and up) would not show that a test catches anything.
            caught = run_suite() == 1
        finally:
            target.write_bytes(originals[name])
        print("%s  %s" % ("caught  " if caught else "SURVIVED", fault))
        if not caught:
            survived.append(fault)
    print("%d of %d faults caught" % (len(FAULTS) - len(survived), len(FAULTS)))
    return 1 if survived else 0


if __name__ == "__main__":
    import mutation_tree
    sys.exit(mutation_tree.run(main, __file__))
