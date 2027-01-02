"""A seed drops a whole schema, so a DATABASE_URL that names another database is never silently passed over."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from seed_target import LOCAL, target_dsn  # noqa: E402


def test_the_seed_takes_the_named_test_database_or_the_local_one(monkeypatch):
    monkeypatch.delenv("ANALYTICS_TEST_DSN", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert target_dsn() == LOCAL
    monkeypatch.setenv("DATABASE_URL", LOCAL)
    assert target_dsn() == LOCAL
    monkeypatch.setenv("ANALYTICS_TEST_DSN", "postgresql://a@b/c")
    monkeypatch.setenv("DATABASE_URL", "postgresql://a@b/other")
    assert target_dsn() == "postgresql://a@b/c"


def test_only_database_url_naming_another_database_stops_the_seed(monkeypatch):
    monkeypatch.delenv("ANALYTICS_TEST_DSN", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql://a@db.example/live")
    with pytest.raises(SystemExit, match="ANALYTICS_TEST_DSN"):
        target_dsn()
