"""Give each company its own schema of views over the marts, and a role that can read that schema and nothing else.

    schema   aq_t_<company_id>            one view per mart: `select * from analytics_aqua.<mart> where company_id = '<company_id>'`
    role     aq_t_<company_id>_reader     NOLOGIN; usage on its own schema, select on its own views, and no right at all on the marts schema or the raw schema

The views run with the privileges of the role that built them, so the reader can read through them without any right on the tables underneath. That is the whole boundary
of the warehouse side: a reader of company A cannot name a table of company B, cannot read the shared marts and cannot read the raw rows, and the `where company_id` is
inside the view, not in a query the reader writes. Nothing here names a company: the list of marts comes from the marts schema itself and the list of companies from the raw
`companies` table, so a new company file needs no change here.

dbt drops and recreates a mart table on every run, which drops the views on it, so the views are rebuilt after every `dbt build` (onboard.py does that, for every company).
"""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import generate_aquatics as gen  # noqa: E402
import pgdb  # noqa: E402

MARTS_SCHEMA = "analytics_aqua"
RAW_SCHEMA = "aq_raw"
q = pgdb.quote_ident


def names(company_id: str) -> tuple[str, str]:
    """The schema and the role of one company. The id is checked against the same pattern the company file is, because it becomes part of an identifier."""
    if not gen.COMPANY_ID_RE.match(company_id):
        raise ValueError(f"{company_id!r} is not a valid company id")
    return f"aq_t_{company_id}", f"aq_t_{company_id}_reader"


def marts(cur, marts_schema: str = MARTS_SCHEMA) -> list[str]:
    cur.execute("select table_name from information_schema.tables where table_schema = %s and table_type = 'BASE TABLE' order by table_name", (marts_schema,))
    return [r[0] for r in cur.fetchall()]


def expose(cur, company_id: str, marts_schema: str = MARTS_SCHEMA, raw_schema: str = RAW_SCHEMA) -> list[str]:
    """(Re)build one company's schema, views and role. Returns the mart names exposed. Safe to run again."""
    schema, role = names(company_id)
    cur.execute("select 1 from pg_roles where rolname = %s", (role,))
    if cur.fetchone() is None:
        cur.execute(f"create role {q(role)} nologin")
    cur.execute(f"create schema if not exists {q(schema)}")
    tables = marts(cur, marts_schema)
    for t in tables:
        cur.execute(f"drop view if exists {q(schema)}.{q(t)}")
        cur.execute(f"create view {q(schema)}.{q(t)} as select * from {q(marts_schema)}.{q(t)} where company_id = '{company_id}'")
    # nobody but the owner reads the shared marts or the raw rows; the reader gets its own schema only
    for s in (marts_schema, raw_schema):
        cur.execute(f"revoke all on schema {q(s)} from public")
        cur.execute(f"revoke all on all tables in schema {q(s)} from public")
        cur.execute(f"revoke all on schema {q(s)} from {q(role)}")
    cur.execute(f"revoke all on schema {q(schema)} from public")
    cur.execute(f"grant usage on schema {q(schema)} to {q(role)}")
    cur.execute(f"grant select on all tables in schema {q(schema)} to {q(role)}")
    return tables


def expose_all(cur, marts_schema: str = MARTS_SCHEMA, raw_schema: str = RAW_SCHEMA) -> dict[str, list[str]]:
    cur.execute(f"select company_id from {q(raw_schema)}.companies order by company_id")
    return {c: expose(cur, c, marts_schema, raw_schema) for (c,) in cur.fetchall()}


def table_fingerprint(cur, qualified: str, company_id: str) -> tuple[int, str]:
    """Row count and an md5 over the rows of one company in one table, each row as text and the rows in text order, so the same rows give the same checksum."""
    cur.execute(f"select count(*), coalesce(md5(string_agg(t::text, '|' order by t::text)), '') from (select * from {qualified} where company_id = %s) as t", (company_id,))
    rows, checksum = cur.fetchone()
    return int(rows), checksum


def company_fingerprint(cur, company_id: str, marts_schema: str = MARTS_SCHEMA, raw_schema: str = RAW_SCHEMA) -> dict:
    """Row count and checksum of every raw table and every mart for one company, and one total of each."""
    from schema import RAW_TABLES

    out = {"raw": {}, "marts": {}}
    for t in RAW_TABLES:
        out["raw"][t] = table_fingerprint(cur, f"{q(raw_schema)}.{q(t)}", company_id)
    for t in marts(cur, marts_schema):
        out["marts"][t] = table_fingerprint(cur, f"{q(marts_schema)}.{q(t)}", company_id)
    for part in ("raw", "marts"):
        digest = hashlib.md5("|".join(f"{t}:{n}:{c}" for t, (n, c) in sorted(out[part].items())).encode()).hexdigest()
        out[part + "_total"] = (sum(n for n, _ in out[part].values()), digest)
    return out


def main() -> int:
    import argparse
    import json

    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--fingerprint", metavar="COMPANY", help="print the row count and checksum of one company's raw tables and marts")
    ap.add_argument("--tables", action="store_true", help="with --fingerprint: every table, not only the two totals")
    ap.add_argument("--as-reader", metavar="COMPANY", help="run --query as that company's reader role and print the rows (or the refusal)")
    ap.add_argument("--query")
    ap.add_argument("--dsn")
    args = ap.parse_args()
    conn = pgdb.connect(args.dsn)
    try:
        with conn.cursor() as cur:
            if args.as_reader:
                try:
                    cur.execute(f"set role {q(names(args.as_reader)[1])}")
                    cur.execute(args.query)
                    for row in cur.fetchall():
                        print(row)
                except Exception as exc:  # the point of the command is to show a refusal
                    print(str(exc).strip().splitlines()[0])
                    return 1
            elif args.fingerprint:
                names(args.fingerprint)
                fp = company_fingerprint(cur, args.fingerprint)
                if args.tables:
                    print(json.dumps({k: v for k, v in fp.items() if k in ("raw", "marts")}, indent=1))
                print("%s raw   rows %6d  checksum %s" % ((args.fingerprint,) + tuple(fp["raw_total"])))
                print("%s marts rows %6d  checksum %s" % ((args.fingerprint,) + tuple(fp["marts_total"])))
            else:
                for company, tables in expose_all(cur).items():
                    print(f"{company}: {len(tables)} views in {names(company)[0]}, role {names(company)[1]}")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


