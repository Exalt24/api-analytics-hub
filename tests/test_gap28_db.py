"""Round 28 of the gap review, live use: a store that cannot be reached for its stock is said so in words."""

from __future__ import annotations

import pytest
from test_gap11_db import client, connect, world  # noqa: F401  the fixtures are used by name
from test_gap12_db import empty, shops
from inventory_fixtures import needs_db

pytestmark = needs_db

from app.connectors.base import RateLimited  # noqa: E402


@pytest.mark.parametrize("detail, said", [("transport failure: ConnectError", "the store did not answer"),
                                          ("Shopify 503", "the store did not answer"),
                                          ("shop call bucket exhausted", "the store asked us to slow down")])
def test_a_store_that_cannot_be_read_for_stock_is_said_so_in_words(world, client, monkeypatch, detail, said):
    tenant = world[0]
    empty(tenant)
    only = connect(tenant, "shopify", "away.myshopify.com")
    shops(monkeypatch, {only: RateLimited(detail=detail)})
    answer = client("post", "/api/inventory/stock")
    assert answer.status_code == 424
    assert answer.json()["detail"] == "The stock of away.myshopify.com could not be read: %s. Try again in a few minutes." % said
