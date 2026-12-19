"""Anti-corruption layer: translate a 3PL provider's payload into this domain's own commands.

The carrier's words never enter the aggregates. A provider status that is not in the table is rejected here with a reason, so the domain model never has
to know a provider exists; a second provider means a second table, not a change to Shipment.
"""
from __future__ import annotations

from datetime import datetime

CARRIER_STATUS = {
    "LABEL_PRINTED": "label_created",
    "PICKED_UP": "in_transit",
    "IN_TRANSIT": "in_transit",
    "OUT_FOR_DELIVERY": "out_for_delivery",
    "DELIVERED": "delivered",
    "RETURNED_TO_SENDER": "returned",
}


class UntranslatableEvent(Exception):
    pass


def to_shipment_command(payload: dict) -> tuple[str, str, str, datetime]:
    """Returns (event_id, shipment_id, domain status, occurred_at) or raises UntranslatableEvent."""
    try:
        status = CARRIER_STATUS[str(payload["status"]).upper()]
        return str(payload["event_id"]), str(payload["tracking_ref"]), status, datetime.fromisoformat(str(payload["occurred_at"]).replace("Z", "+00:00"))
    except KeyError as e:
        raise UntranslatableEvent(f"missing or unknown {e}") from e
    except ValueError as e:
        raise UntranslatableEvent("bad occurred_at") from e
