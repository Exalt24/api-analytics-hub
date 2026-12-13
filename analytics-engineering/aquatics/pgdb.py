"""One small Postgres door for the aquatics scripts: psycopg2 (the dbt virtualenv has it) or psycopg 3 (the repo's own virtualenv has it), whichever imports.

The warehouse is the throwaway local container of analytics-engineering/README.md (port 5441, user and password ae). AE_PG_DSN overrides it.
"""
from __future__ import annotations

import io
import os
import time

try:  # the dbt virtualenv
    import psycopg2 as _pg

    DRIVER = 2
except ImportError:  # the repo's virtualenv
    import psycopg as _pg

    DRIVER = 3

DEFAULT_DSN = os.environ.get("AE_PG_DSN", "postgresql://ae:ae@127.0.0.1:5441/warehouse")


def connect(dsn: str | None = None, *, autocommit: bool = True):
    # A busy Windows machine can run out of local ports for a moment (every closed connection waits in TIME_WAIT), so a refused connect is tried again a few times.
    last: Exception | None = None
    for attempt in range(6):
        try:
            conn = _pg.connect(dsn or DEFAULT_DSN, connect_timeout=5)
            conn.autocommit = autocommit
            return conn
        except _pg.OperationalError as exc:
            last = exc
            time.sleep(0.5 * (attempt + 1))
    raise last  # type: ignore[misc]


def quote_ident(name: str) -> str:
    """A name as one SQL identifier. Company ids are checked against a strict pattern before they get here; this is the second lock."""
    return '"' + str(name).replace('"', '""') + '"'


def copy_csv(cur, table: str, columns: list[str], text: str) -> None:
    """COPY CSV text (an empty field is a null) into schema.table; `table` is already quoted."""
    sql = f"copy {table} ({', '.join(quote_ident(c) for c in columns)}) from stdin with (format csv, null '')"
    if DRIVER == 2:
        cur.copy_expert(sql, io.StringIO(text))
    else:
        with cur.copy(sql) as cp:
            cp.write(text)
