"""Review rounds 48 and 49: which store's parcel a dispute is answered with, and erased addresses staying erased. No service is needed."""
from pathlib import Path

from app.automations import shipping
from app.automations.disputes import _parcels


def parcel(order_id, number, shop_order_id=None):
    return {"order_id": order_id, "shop_order_id": shop_order_id, "tracking_number": number, "delivered_at": None}


def numbers(found):
    return [s["tracking_number"] for s in found]


def test_a_dispute_takes_only_its_own_stores_parcels():
    shipped = [parcel("#1001", "NORTH", "111"), parcel("#1001.1", "SOUTH", "222"), parcel("#1002", "SOUTH-2", "333")]
    assert numbers(_parcels(shipped, "111", "#1001", True)) == ["NORTH"]
    assert numbers(_parcels(shipped, "444", "#1002", True)) == [], "north never shipped its #1002"
    assert numbers(_parcels(shipped, "111", "#1001", False)) == ["NORTH"]


def test_a_typed_parcel_is_taken_by_its_number_only_where_there_is_one_store():
    typed = [parcel("1001", "TYPED")]
    assert numbers(_parcels(typed, "111", "#1001", False)) == ["TYPED"]
    assert numbers(_parcels(typed, "111", "#1001", True)) == []
    # followed under Shopify's own id, which is one store's alone
    assert numbers(_parcels([parcel("111", "BY-ID")], "111", "#1001", True)) == ["BY-ID"]


def test_no_write_of_a_runs_state_goes_round_the_erasure_check():
    # a run writes back the state it read before its vendor calls, and an erasure may have landed since: every such write takes _STATE
    source = Path(shipping.__file__).read_text(encoding="utf-8")
    assert "set state = $" not in source
    assert source.count('"update shipment set " + _STATE') == 4
