"""Breaks the stand-in and the factory on purpose, one rule at a time, and runs the tests on each copy.

A mutant that leaves the tests green means no test checks that rule. Usage:
    python dr-lab/mutants.py
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
S, F = "zvm_standin.py", "Invoke-VpgFactory.ps1"

MUTANTS = [
    ("stand-in accepts any password", S, "ok = user == USER and password == PASSWORD", "ok = user == USER"),
    ("stand-in skips the session check", S, "if token and token in self.state.sessions:", "if True:"),
    ("stand-in lets RPO go to 0", S, "RPO_MIN, RPO_MAX = 60, 86400", "RPO_MIN, RPO_MAX = 0, 86400"),
    ("stand-in lets RPO go past a day", S, "RPO_MIN, RPO_MAX = 60, 86400", "RPO_MIN, RPO_MAX = 60, 10**9"),
    ("stand-in lets the journal be 0 hours", S, "JOURNAL_MIN, JOURNAL_MAX = 1, 720", "JOURNAL_MIN, JOURNAL_MAX = 0, 720"),
    ("stand-in allows a machine in two groups", S, "if other is not None:", "if False:"),
    ("stand-in allows a duplicate group name", S, 'elif any(v["Name"] == name for v in st.vpgs.values()):', "elif False:"),
    ("stand-in allows two tests at once", S, 'if vpg["Testing"]:\n                return self._error(409, "A failover test is already running', 'if False:\n                return self._error(409, "A failover test is already running'),
    ("stand-in records every test as passed", S, '"Success": bool((body or {}).get("FailoverTestSuccess", False))', '"Success": True'),
    ("stand-in accepts a stop with no start", S, 'if not vpg["Testing"]:', "if False:"),
    ("factory exits 0 on a failed sign-in", F, "        exit 3", "        exit 0"),
    ("factory accepts RPO of 10", F, "$rpo -lt 60", "$rpo -lt 0"),
    ("factory accepts a 0 hour journal", F, "$jh -lt 1", "$jh -lt 0"),
    ("factory ignores a machine another group protects", F, "$protectedBy[$n] -ne $r.vpg", "$false"),
    ("factory ignores a machine claimed twice in the CSV", F, "$vmOwner[$n] -ne $r.vpg", "$false"),
    ("factory re-creates a group that exists", F, "elseif ($existingNames.ContainsKey($r.vpg)) { 'exists' }", "elseif ($false) { 'exists' }"),
    ("factory counts a group verified without the read back", F, "if ($v -and $v.ConfiguredRpoSeconds -eq $row.RpoSeconds -and $v.VmsCount -eq $row.VmIds.Count -and $v.JournalHistoryInHours -eq $row.JournalHours) {", "if ($true) {"),
    ("factory exits 0 when a group did not verify", F, " -or $result.Verified -lt $result.Created", ""),
    ("factory exits 0 with conflicts in a plan", F, "if ($result.Conflicts) { exit 2 }", ""),
    ("assess reads RPO the wrong way round", F, "$v.ActualRPO -gt $v.ConfiguredRpoSeconds", "$v.ActualRPO -lt $v.ConfiguredRpoSeconds"),
    ("assess never calls an old test old", F, "elseif (([datetime]$v.LastTest.Time).ToUniversalTime() -lt $cutoff)", "elseif ($false)"),
    ("assess ignores a failed test", F, "elseif (-not $v.LastTest.Success)", "elseif ($false)"),
    ("assess ignores a short journal", F, "$v.JournalHistoryInHours -lt $MinJournalHours", "$false"),
    ("assess ignores unprotected machines", F, "if (-not $protected.ContainsKey($vm.VmName))", "if ($false)"),
    ("failover test treats every group as recent", F, "-or (([datetime]$v.LastTest.Time).ToUniversalTime() -lt $cutoff)", "-or $false"),
    ("failover test calls a busy group a failure", F, "if ($start.Status -eq 409)", "if ($start.Status -eq 999)"),
    ("as-built leaves out the rollback step", F, "4. Roll back: reverse-protect", "4. Skip: reverse-protect"),
    ("as-built shows the wrong recovery network in the summary line", F, "recovery network $($v.FailoverNetwork).", "recovery network unknown."),
    ("as-built shows the wrong recovery network in the test step", F, "log in to the recovery network $($v.FailoverNetwork), check", "log in to the recovery network unknown, check"),
    ("as-built table drops the journal column value", F, "| $($v.JournalHistoryInHours) | $($v.FailoverNetwork) |", "| 0 | $($v.FailoverNetwork) |"),
]


def run_tests(copy: Path) -> bool:
    env = dict(os.environ, DRLAB_DIR=str(copy))
    p = subprocess.run([sys.executable, "-m", "pytest", str(copy / "tests"), "-x", "-q", "-p", "no:cacheprovider"],
                       env=env, capture_output=True, text=True, encoding="utf-8", timeout=900)
    return p.returncode == 0


def main() -> int:
    caught = 0
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp) / "base"
        shutil.copytree(HERE, base, ignore=shutil.ignore_patterns("__pycache__", "iscsi", ".pytest_cache"))
        if not run_tests(base):
            print("BASELINE FAILS")
            return 1
        print("BASELINE passes")
        for name, fname, old, new in MUTANTS:
            copy = Path(tmp) / "m"
            if copy.exists():
                shutil.rmtree(copy)
            shutil.copytree(base, copy)
            path = copy / fname
            text = path.read_text(encoding="utf-8")
            if old not in text:
                print(f"NOT-APPLIED {name}")
                continue
            path.write_text(text.replace(old, new, 1), encoding="utf-8")
            if run_tests(copy):
                print(f"SURVIVED    {name}")
            else:
                caught += 1
                print(f"CAUGHT      {name}")
    print(f"caught {caught} of {len(MUTANTS)}")
    return 0 if caught == len(MUTANTS) else 1


if __name__ == "__main__":
    sys.exit(main())
