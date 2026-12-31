"""A fault planted in a function that a later migration redefines changes nothing that runs, so its check can never fail. This reads every mutation script's SQL targets and refuses one."""
import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = sorted((ROOT / "migrations").glob("*.sql"))
SCRIPTS = sorted((ROOT / "tests").glob("mutation_check*.py"))
FUNCTION = re.compile(r"create\s+(?:or\s+replace\s+)?function\s+(\w+)\s*\(.*?\$(\w*)\$.*?\$\2\$", re.I | re.S)


def _load(script: Path):
    spec = importlib.util.spec_from_file_location("planted_" + script.stem, script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sql_targets(module):
    """(name, migration, the text the fault replaces) for every mutant of a migration, whatever shape the script's table has."""
    paths = {key: path for key, path in getattr(module, "TARGETS", {}).items() if isinstance(key, str) and isinstance(path, (str, Path))}
    single = getattr(module, "MIGRATION", None)
    for mutant in getattr(module, "MUTATIONS", []):
        parts = list(mutant.values()) if isinstance(mutant, dict) else list(mutant)
        strings = [p for p in parts if isinstance(p, str)]
        path = next((Path(paths[s]) for s in strings if s in paths), None)
        if path is None and single is not None:
            path = Path(single)
        if path is None or path.suffix != ".sql":
            continue
        path = path if path.is_absolute() else ROOT / path
        text = path.read_text(encoding="utf-8")
        old = next((s for s in strings if s not in paths and len(s) > 3 and s in text), None)
        if old is not None:
            yield " / ".join(strings[:2])[:120], path, old


def _superseded(path: Path, old: str) -> str | None:
    text = path.read_text(encoding="utf-8")
    at = text.index(old)
    for found in FUNCTION.finditer(text):
        if found.start() <= at < found.end():
            name = found.group(1)
            again = re.compile(r"create\s+(?:or\s+replace\s+)?function\s+%s\s*\(" % re.escape(name), re.I)
            later = [m.name for m in MIGRATIONS if m.name > path.name and again.search(m.read_text(encoding="utf-8"))]
            if later:
                return "%s is redefined by %s" % (name, later[-1])
    return None


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.stem)
def test_no_fault_is_planted_in_a_function_a_later_migration_replaced(script):
    dead = ["%s: %s" % (name, why) for name, path, old in _sql_targets(_load(script)) for why in [_superseded(path, old)] if why]
    assert dead == []


def test_the_reader_finds_sql_targets_and_knows_a_replaced_function():
    inventory = _load(ROOT / "tests" / "mutation_check_inventory.py")
    assert len(list(_sql_targets(inventory))) > 20
    first = ROOT / "migrations" / "021_purchase_orders.sql"
    assert "redefined by" in _superseded(first, "if new.quantity_received < old.quantity_received then")
