"""Which database a seed script rewrites. A seed drops the public schema, so the choice is never guessed."""
from __future__ import annotations

import os

LOCAL = "postgresql://analytics:analytics@127.0.0.1:5433/analytics"


def target_dsn() -> str:
    """ANALYTICS_TEST_DSN, else the compose database. With only DATABASE_URL set, and naming another database, nothing is rewritten."""
    asked = os.environ.get("ANALYTICS_TEST_DSN")
    if asked:
        return asked
    other = os.environ.get("DATABASE_URL")
    if other and other != LOCAL:
        raise SystemExit("DATABASE_URL names another database. This script drops the public schema of the database it seeds: set ANALYTICS_TEST_DSN to that one.")
    return LOCAL
