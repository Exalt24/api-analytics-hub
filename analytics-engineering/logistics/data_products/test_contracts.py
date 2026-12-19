"""Contract tests for the data products. They need the local logistics Postgres (skipped when it is not up)."""
from __future__ import annotations

import copy
import sys
from pathlib import Path

import psycopg2
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import common  # noqa: E402
import contract_check as cc  # noqa: E402
import generate  # noqa: E402


@pytest.fixture()
def conn():
    try:
        c = common.connect()
    except psycopg2.OperationalError:
        pytest.skip("local Postgres on LOGI_DSN is not running")
    common.reset(c)
    generate.load(c, shipments=200, variances=4)
    yield c
    c.close()


CONTRACT = cc.load()


@pytest.mark.parametrize("product", CONTRACT["products"], ids=lambda p: p["name"])
def test_each_product_holds_its_contract_on_generated_data(conn, product):
    assert cc.check_product(conn, product) == []


def test_every_product_has_a_domain_an_owner_and_its_own_domain_prefix():
    for p in CONTRACT["products"]:
        assert cc.describe_problems(p) == []
    assert {p["domain"] for p in CONTRACT["products"]} == {"shipping", "inventory"}
    bad = copy.deepcopy(CONTRACT["products"][0])
    bad["owner"] = ""
    bad["name"] = "inventory.shipment_cycle"
    assert len(cc.describe_problems(bad)) == 2


def test_a_renamed_column_in_the_mart_breaks_the_contract(conn):
    with conn.cursor() as cur:
        cur.execute("drop view logi.mart_shipment_cycle")
        cur.execute("create view logi.mart_shipment_cycle as select tenant_id, carrier, count(*) as n_shipments, count(*) as delivered, 1.0::numeric as avg_hours_to_deliver from logi.shipments group by 1, 2")
    problems = cc.check_product(conn, CONTRACT["products"][0])
    assert any("shipments is promised and missing" in p for p in problems) and any("n_shipments exists but is not in the contract" in p for p in problems)


def test_a_changed_type_is_reported(conn):
    with conn.cursor() as cur:
        cur.execute("drop view logi.mart_inventory_reconciliation")
        cur.execute("create view logi.mart_inventory_reconciliation as select tenant_id, sku, warehouse, ledger_on_hand::bigint as ledger_on_hand, wms_on_hand, variance, status from (select 'a'::text tenant_id, 'b'::text sku, 'c'::text warehouse, 1 ledger_on_hand, 1 wms_on_hand, 0 variance, 'match'::text status) x")
    assert any("ledger_on_hand is bigint, the contract says integer" in p for p in cc.check_product(conn, CONTRACT["products"][1]))


def test_quality_rules_catch_duplicates_nulls_and_values_outside_the_list(conn):
    prod = copy.deepcopy(CONTRACT["products"][1])
    with conn.cursor() as cur:
        cur.execute("drop view logi.mart_inventory_reconciliation")
        cur.execute("""create view logi.mart_inventory_reconciliation as select * from (values
            ('a'::text,'s1'::text,'w'::text, 1, 1, 0, 'match'::text), ('a','s1','w', 1, 1, 0, 'match'), ('a','s2','w', 1, 1, 0, 'odd'), (null,'s3','w', 1, 1, 0, 'match'))
            v(tenant_id, sku, warehouse, ledger_on_hand, wms_on_hand, variance, status)""")
    text = " ".join(cc.check_product(conn, prod))
    assert "has nulls" in text
    prod["columns"][0]["nullable"] = True
    text = " ".join(cc.check_product(conn, prod))
    assert "is not unique" in text and "outside" in text


def test_breaking_change_detection_separates_additions_from_breaks():
    new = copy.deepcopy(CONTRACT)
    new["products"][0]["columns"].append({"name": "late", "type": "bigint", "nullable": True})
    assert cc.breaking_changes(CONTRACT, new) == []
    new["products"][0]["columns"] = [c for c in new["products"][0]["columns"] if c["name"] != "carrier"]
    new["products"][1]["columns"][3]["type"] = "bigint"
    new["products"][1]["columns"][0]["nullable"] = True
    out = " ".join(cc.breaking_changes(CONTRACT, new))
    assert "carrier was removed" in out and "changed type integer to bigint" in out and "became nullable" in out
    assert cc.breaking_changes(CONTRACT, {"products": []}) == ["product shipping.shipment_cycle was removed", "product inventory.stock_reconciliation was removed"]
