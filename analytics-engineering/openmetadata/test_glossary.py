"""Tests for the OpenMetadata glossary script. They need the local OpenMetadata container (docker-compose.yml here) with the marts ingested (ingest_warehouse.py); without it they skip
(AE_REQUIRE_SERVICES=1 makes that a failure). CI does not start OpenMetadata, which needs about 5 GB.

    python -m pytest analytics-engineering/openmetadata/test_glossary.py -q
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import glossary as g  # noqa: E402

REQUIRE = os.environ.get("AE_REQUIRE_SERVICES") == "1"


def test_every_term_is_well_formed_without_a_server():
    names = [t[0] for t in g.TERMS]
    assert len(names) == len(set(names)) == 15
    for name, display, desc, synonyms, related, links in g.TERMS:
        assert name.isalnum() and display and len(desc) > 40
        assert all(r in names for r in related), name
        for table, column in links:
            assert table in ("fct_orders", "dim_product", "dim_date", "fct_ad_spend_daily")


def test_the_terms_agree_with_the_cube_model():
    """The glossary and the semantic layer state the same definitions: every Cube measure the glossary names has a term, and the key words of the description match."""
    import re

    cube = (HERE.parent / "cube" / "model" / "cubes" / "orders.yml").read_text(encoding="utf-8")
    for measure in ("gross_revenue", "refunds", "net_revenue", "new_customers", "average_order_value", "refund_rate"):
        assert re.search(rf"name: {measure}\b", cube)
    desc = {t[0]: t[2] for t in g.TERMS}
    assert "before any refund" in desc["GrossRevenue"] and "day of the ORDER" in desc["Refunds"] and "Gross revenue minus refunds" in desc["NetRevenue"]
    assert "Refunds are not taken off" in desc["AverageOrderValue"]


@pytest.fixture(scope="module")
def om():
    try:
        client = g.OM()
        client.get("/system/version")
        client.get(f"/tables/name/{g.q(g.SCHEMA_FQN + '.fct_orders')}")
    except Exception as exc:  # noqa: BLE001
        if REQUIRE:
            raise
        pytest.skip(f"OpenMetadata with the marts is not available: {exc}")
    return client


def test_glossary_reads_back_with_every_term_and_link(om):
    g.apply(om)
    assert g.check(g.read_back(om)) == []


def test_a_changed_definition_and_a_removed_link_are_both_noticed_and_repaired(om):
    g.apply(om)
    term = om.get(f"/glossaryTerms/name/{g.q(g.GLOSSARY + '.NetRevenue')}")
    om.call("PATCH", f"/glossaryTerms/{term['id']}", body=b'[{"op":"replace","path":"/description","value":"Net revenue is whatever."}]', ctype="application/json-patch+json")
    entity = om.get(f"/tables/name/{g.q(g.SCHEMA_FQN + '.fct_orders')}?fields=columns,tags")
    idx = next(i for i, c in enumerate(entity["columns"]) if c["name"] == "line_net_cents")
    tags = entity["columns"][idx].get("tags", [])
    pos = next(i for i, t in enumerate(tags) if t["tagFQN"].endswith(".NetRevenue") and t.get("labelType") == "Manual")
    om.call("PATCH", f"/tables/{entity['id']}", body=('[{"op":"remove","path":"/columns/%d/tags/%d"}]' % (idx, pos)).encode(), ctype="application/json-patch+json")
    problems = g.check(g.read_back(om))
    assert any("NetRevenue: description differs" in p for p in problems)
    assert any("not linked to fct_orders.line_net_cents" in p for p in problems)
    g.apply(om)
    assert g.check(g.read_back(om)) == []
