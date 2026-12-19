"""Data product contracts: each domain publishes its products with an owner, a column contract and quality rules, and a check holds the data to them.

    python analytics-engineering/logistics/data_products/contract_check.py       (against the local logistics Postgres)

check_product() reads the live relation and returns a list of problems (empty means the contract holds). breaking_changes() compares two versions of the
contract file: a removed product or column, a changed type or a column that stops being nullable-safe is breaking; an added column is not.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).parent


def load(path: Path = HERE / "products.json") -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def describe_problems(product: dict) -> list[str]:
    p = []
    for key in ("name", "domain", "owner", "relation", "columns", "quality", "sla"):
        if not product.get(key):
            p.append(f"{product.get('name', '?')}: missing {key}")
    if product.get("name") and not product["name"].startswith(product.get("domain", "\0") + "."):
        p.append(f"{product['name']}: the name must start with its domain")
    return p


def check_product(conn, product: dict) -> list[str]:
    problems = describe_problems(product)
    schema, rel = product["relation"].split(".")
    with conn.cursor() as cur:
        cur.execute("select column_name, data_type from information_schema.columns where table_schema = %s and table_name = %s order by ordinal_position", (schema, rel))
        actual = dict(cur.fetchall())
        declared = {c["name"]: c for c in product["columns"]}
        for name, col in declared.items():
            if name not in actual:
                problems.append(f"{product['name']}: column {name} is promised and missing")
            elif actual[name] != col["type"]:
                problems.append(f"{product['name']}: column {name} is {actual[name]}, the contract says {col['type']}")
        for name in actual:
            if name not in declared:
                problems.append(f"{product['name']}: column {name} exists but is not in the contract")
        if problems:
            return problems
        rel_sql = f"{schema}.{rel}"
        for c in product["columns"]:
            if not c["nullable"]:
                cur.execute(f"select count(*) from {rel_sql} where {c['name']} is null")
                if cur.fetchone()[0]:
                    problems.append(f"{product['name']}: {c['name']} has nulls but the contract says not null")
        for q in product["quality"]:
            if q["rule"] == "unique":
                cols = ", ".join(q["columns"])
                cur.execute(f"select count(*) from (select {cols} from {rel_sql} group by {cols} having count(*) > 1) d")
                if cur.fetchone()[0]:
                    problems.append(f"{product['name']}: ({cols}) is not unique")
            elif q["rule"] == "min":
                cur.execute(f"select count(*) from {rel_sql} where {q['column']} < %s", (q["value"],))
                if cur.fetchone()[0]:
                    problems.append(f"{product['name']}: {q['column']} below {q['value']}")
            elif q["rule"] == "at_most_column":
                cur.execute(f"select count(*) from {rel_sql} where {q['column']} > {q['other']}")
                if cur.fetchone()[0]:
                    problems.append(f"{product['name']}: {q['column']} is larger than {q['other']}")
            elif q["rule"] == "accepted_values":
                cur.execute(f"select count(*) from {rel_sql} where {q['column']} <> all(%s)", (q["values"],))
                if cur.fetchone()[0]:
                    problems.append(f"{product['name']}: {q['column']} holds a value outside {q['values']}")
            else:
                problems.append(f"{product['name']}: unknown rule {q['rule']}")
    return problems


def breaking_changes(old: dict, new: dict) -> list[str]:
    out = []
    new_by_name = {p["name"]: p for p in new["products"]}
    for op in old["products"]:
        np_ = new_by_name.get(op["name"])
        if np_ is None:
            out.append(f"product {op['name']} was removed")
            continue
        ncols = {c["name"]: c for c in np_["columns"]}
        for c in op["columns"]:
            n = ncols.get(c["name"])
            if n is None:
                out.append(f"{op['name']}: column {c['name']} was removed")
            elif n["type"] != c["type"]:
                out.append(f"{op['name']}: column {c['name']} changed type {c['type']} to {n['type']}")
            elif c["nullable"] is False and n["nullable"] is True:
                out.append(f"{op['name']}: column {c['name']} became nullable")
        if np_["owner"] != op["owner"]:
            pass  # a change of owner is allowed; it is not a consumer break
    return out


if __name__ == "__main__":
    sys.path.insert(0, str(HERE.parent))
    from common import connect
    conn = connect()
    bad = [p for prod in load()["products"] for p in check_product(conn, prod)]
    print("\n".join(bad) or "all data product contracts hold")
    sys.exit(1 if bad else 0)
