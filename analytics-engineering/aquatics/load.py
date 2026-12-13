"""Load one company's generated rows into the raw schema `aq_raw`, replacing only that company's rows.

    python analytics-engineering/aquatics/load.py --config analytics-engineering/aquatics/companies/harbor.json

The tables are created when missing (same columns as schema.py, no keys: dbt's tests are what check the data). A load deletes the rows WHERE company_id = the company
and copies the new ones in one transaction, so loading company B never touches company A and loading the same company twice leaves the same rows.
"""
from __future__ import annotations

import argparse
import csv
import io
import sys
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import generate_aquatics as gen  # noqa: E402
import pgdb  # noqa: E402
from schema import RAW_TABLES  # noqa: E402

RAW_SCHEMA = "aq_raw"
PG_TYPES = {"text": "text", "bigint": "bigint", "date": "date"}


def ensure_tables(cur, schema: str = RAW_SCHEMA) -> None:
    cur.execute(f"create schema if not exists {pgdb.quote_ident(schema)}")
    for table, cols in RAW_TABLES.items():
        cur.execute(f"create table if not exists {pgdb.quote_ident(schema)}.{pgdb.quote_ident(table)} (" + ", ".join(f"{pgdb.quote_ident(c)} {PG_TYPES[t]}" for c, t in cols) + ")")


def load_company(rows: dict[str, list[list]], company_id: str, dsn: str | None = None, schema: str = RAW_SCHEMA) -> dict[str, int]:
    """Replace the rows of one company in every raw table. Returns the row count per table as read back from the database."""
    conn = pgdb.connect(dsn, autocommit=False)
    counts: dict[str, int] = {}
    try:
        with conn.cursor() as cur:
            ensure_tables(cur, schema)
            for table, cols in RAW_TABLES.items():
                fq = f"{pgdb.quote_ident(schema)}.{pgdb.quote_ident(table)}"
                cur.execute(f"delete from {fq} where company_id = %s", (company_id,))
                buf = io.StringIO(newline="")
                w = csv.writer(buf, lineterminator="\n")
                for r in rows[table]:
                    w.writerow(["" if v is None else (v.isoformat() if isinstance(v, date) else v) for v in r])
                if rows[table]:
                    pgdb.copy_csv(cur, fq, [c for c, _ in cols], buf.getvalue())
                cur.execute(f"select count(*) from {fq} where company_id = %s", (company_id,))
                counts[table] = cur.fetchone()[0]
        conn.commit()
    finally:
        conn.close()
    return counts


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--config", required=True)
    ap.add_argument("--dsn")
    args = ap.parse_args()
    cfg = gen.load_config(Path(args.config))
    counts = load_company(gen.build(cfg), cfg["company_id"], args.dsn)
    for t, n in counts.items():
        print(f"{t}: {n} rows")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
