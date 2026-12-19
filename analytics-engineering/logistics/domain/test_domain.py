"""Tests for the two bounded contexts and the anti-corruption layer. Pure Python, no database."""
from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone

import pytest

import acl
import inventory
import shipping

T0 = datetime(2026, 12, 19, 8, 0, tzinfo=timezone.utc)


def at(m):
    return T0 + timedelta(minutes=m)


def test_shipment_moves_forward_and_raises_domain_events():
    s = shipping.Shipment("s1", "acme")
    assert isinstance(s.apply("e1", "in_transit", at(1))[0], shipping.ShipmentDispatched)
    assert s.apply("e2", "out_for_delivery", at(2)) == []
    assert isinstance(s.apply("e3", "delivered", at(3))[0], shipping.ShipmentDelivered)
    assert s.status == "delivered"


def test_an_illegal_jump_is_refused():
    s = shipping.Shipment("s1", "acme")
    with pytest.raises(shipping.IllegalTransition):
        s.apply("e1", "returned", at(1))
    s.apply("e2", "in_transit", at(2))
    with pytest.raises(shipping.IllegalTransition):
        s.apply("e3", "label_created", at(3))


def test_a_redelivered_event_is_a_no_op_and_a_late_one_is_ignored():
    s = shipping.Shipment("s1", "acme")
    s.apply("e1", "in_transit", at(5))
    assert s.apply("e1", "in_transit", at(5)) == []
    assert s.apply("e0", "label_created", at(1)) == [] and s.status == "in_transit"
    assert s.apply("e0", "label_created", at(1)) == []


def test_a_redelivery_that_arrives_after_a_later_status_with_the_same_timestamp_is_not_an_error():
    s = shipping.Shipment("s1", "acme")
    s.apply("e1", "in_transit", at(5))
    s.apply("e2", "delivered", at(5))  # two scans stamped to the same minute
    assert s.apply("e1", "in_transit", at(5)) == []  # the carrier redelivers the first one: not late, not legal, but already applied
    assert s.status == "delivered"


@pytest.mark.parametrize("seed", range(25))
def test_property_any_event_order_ends_legal_and_replays_change_nothing(seed):
    rng = random.Random(seed)
    path = ["in_transit", "out_for_delivery", "delivered", "returned"]
    events = [(f"e{i}", st, at(i)) for i, st in enumerate(path)]
    events += rng.choices(events, k=6)  # duplicates
    rng.shuffle(events)
    s = shipping.Shipment("s", "t")

    def one_pass():
        for eid, st, when in events:
            try:
                s.apply(eid, st, when)
            except shipping.IllegalTransition:
                pass  # refused for now ("returned" before "delivered"); the carrier retries it, which is the next pass
            assert s.status in shipping.LEGAL
    for _ in range(4):  # retries until nothing changes: the shipment must reach the end of the path whatever order the events came in
        before = (s.status, s.updated_at)
        one_pass()
        if (s.status, s.updated_at) == before:
            break
    assert s.status == "returned"
    snapshot = (s.status, s.updated_at, set(s.applied))
    one_pass()
    assert (s.status, s.updated_at, set(s.applied)) == snapshot


def test_stock_never_goes_negative_through_a_pick_and_counts_a_movement_once():
    led = inventory.StockLedger("acme", "SKU-1", "WH")
    led.receive("r1", 10)
    led.receive("r1", 10)
    led.pick("p1", 4, "s1")
    led.pick("p1", 4, "s1")
    assert led.on_hand == 6
    with pytest.raises(inventory.InsufficientStock):
        led.pick("p2", 7, "s2")
    assert led.on_hand == 6
    led.adjust("a1", -9)
    assert led.on_hand == -3  # a count correction is allowed to go below zero; a pick is not


@pytest.mark.parametrize("bad", [0, -1])
def test_receipts_and_picks_must_be_positive(bad):
    led = inventory.StockLedger("a", "s", "w")
    with pytest.raises(ValueError):
        led.receive("r", bad)
    with pytest.raises(ValueError):
        led.pick("p", bad, "s")


def test_the_acl_translates_a_carrier_payload_and_rejects_what_it_cannot():
    eid, sid, status, when = acl.to_shipment_command({"event_id": "x1", "tracking_ref": "s1", "status": "picked_up", "occurred_at": "2026-12-19T08:00:00Z"})
    assert (eid, sid, status) == ("x1", "s1", "in_transit") and when.tzinfo is not None
    for bad in ({"event_id": "x", "tracking_ref": "s", "status": "EXPLODED", "occurred_at": "2026-12-19T08:00:00Z"}, {"status": "DELIVERED"},
                {"event_id": "x", "tracking_ref": "s", "status": "DELIVERED", "occurred_at": "soon"}):
        with pytest.raises(acl.UntranslatableEvent):
            acl.to_shipment_command(bad)


def test_the_contexts_do_not_import_each_other_or_the_carrier_vocabulary():
    """The boundary is a rule, so it is a test: shipping and inventory import neither each other nor the acl, and only the acl knows carrier words."""
    import pathlib
    here = pathlib.Path(__file__).parent
    ship, inv = (here / "shipping.py").read_text(), (here / "inventory.py").read_text()
    assert "import inventory" not in ship and "import acl" not in ship and "OUT_FOR_DELIVERY" not in ship
    assert "import shipping" not in inv and "import acl" not in inv
