"""A fault script never writes to the files it was started from (tests/mutation_tree.py), and every fault script goes through it."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parent

FAULT_SCRIPT = '''import sys
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "source.txt"


def main():
    seen = SOURCE.read_text(encoding="utf-8")
    SOURCE.write_text("a planted fault", encoding="utf-8")
    return 3 if seen == "edited, not committed" else 4


if __name__ == "__main__":
    import mutation_tree
    sys.exit(mutation_tree.run(main, __file__))
'''


def tree(tmp_path: Path) -> Path:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "fault.py").write_text(FAULT_SCRIPT, encoding="utf-8")
    shutil.copy(TESTS / "mutation_tree.py", tmp_path / "tests" / "mutation_tree.py")
    (tmp_path / "source.txt").write_text("committed", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, timeout=60)
    subprocess.run(["git", "-C", str(tmp_path), "add", "-A"], check=True, timeout=60)
    (tmp_path / "source.txt").write_text("edited, not committed", encoding="utf-8")
    return tmp_path


def start(root: Path, **env: str) -> int:
    clean = {k: v for k, v in os.environ.items() if k not in ("CI", "MUTATION_TREE_COPY")}
    return subprocess.run([sys.executable, str(root / "tests" / "fault.py")], env={**clean, **env}, capture_output=True, timeout=120).returncode


def test_the_faults_go_into_a_copy_that_holds_what_is_on_disk(tmp_path):
    root = tree(tmp_path)
    assert start(root) == 3, "the copy holds the edit that was not committed, and the script's answer comes back"
    assert (root / "source.txt").read_text(encoding="utf-8") == "edited, not committed"


def test_ci_runs_in_place_on_its_own_checkout(tmp_path):
    root = tree(tmp_path)
    assert start(root, CI="true") == 3
    assert (root / "source.txt").read_text(encoding="utf-8") == "a planted fault"


def test_every_fault_script_runs_through_the_copy():
    left = [p.name for p in sorted(TESTS.glob("mutation_check*.py")) if "mutation_tree.run(main, __file__)" not in p.read_text(encoding="utf-8")]
    assert left == []
