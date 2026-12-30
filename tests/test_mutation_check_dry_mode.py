"""A mutation check that edits real source must have a dry mode that edits nothing."""

import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DRY = ["affiliate", "auspost", "field_service", "rentroll", "session_confirm"]


def snapshot() -> dict:
    return {path: path.read_bytes() for folder in ("app", "kyc") if (ROOT / folder).is_dir() for path in (ROOT / folder).rglob("*.py")}


def run(name: str, option: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-B", str(HERE / f"mutation_check_{name}.py"), option], cwd=ROOT, capture_output=True, text=True, timeout=60)


@pytest.mark.parametrize("name", DRY)
def test_check_targets_edits_nothing(name):
    before = snapshot()
    done = run(name, "--check-targets")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "nothing was edited" in done.stdout
    assert snapshot() == before


@pytest.mark.parametrize("name", DRY)
def test_an_unknown_option_is_refused_before_any_edit(name):
    before = snapshot()
    done = run(name, "--chek-targets")
    assert done.returncode == 2, done.stdout + done.stderr
    assert snapshot() == before


def test_every_check_has_a_dry_mode_or_works_on_a_copy():
    unsafe = [path.name for path in sorted(HERE.glob("mutation_check*.py"))
              if not any(mark in path.read_text(encoding="utf-8") for mark in ("--check-targets", "TemporaryDirectory", "mkdtemp"))]
    assert unsafe == []
