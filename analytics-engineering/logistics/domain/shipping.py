"""Shipping bounded context: the Shipment aggregate.

The aggregate root owns its status and enforces the rules that must hold together: a shipment only moves forward along the legal path, an event that is
older than the newest one already applied is ignored (carriers deliver out of order), and applying the same event twice changes nothing. It never reads
inventory, the database or a carrier payload; other contexts hear about it through the domain events it returns.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

# A carrier may skip a scan, so any later stage is a legal move forward; only "returned" is reachable from "delivered" alone, and nothing moves back.
LEGAL = {
    "label_created": {"in_transit", "out_for_delivery", "delivered"},
    "in_transit": {"out_for_delivery", "delivered"},
    "out_for_delivery": {"delivered"},
    "delivered": {"returned"},
    "returned": set(),
}


class IllegalTransition(Exception):
    pass


@dataclass(frozen=True)
class ShipmentDispatched:
    shipment_id: str
    tenant_id: str
    at: datetime


@dataclass(frozen=True)
class ShipmentDelivered:
    shipment_id: str
    tenant_id: str
    at: datetime


@dataclass
class Shipment:
    shipment_id: str
    tenant_id: str
    status: str = "label_created"
    updated_at: datetime | None = None
    applied: set[str] = field(default_factory=set)  # event ids already applied: makes a redelivery a no-op

    def apply(self, event_id: str, new_status: str, at: datetime) -> list:
        """Move to new_status. Returns the domain events this change raised (empty for an ignored one)."""
        if event_id in self.applied:
            return []
        if self.updated_at is not None and at < self.updated_at:
            self.applied.add(event_id)  # late arrival: remembered so a second copy is also ignored, never applied
            return []
        if new_status == self.status:
            self.applied.add(event_id)
            return []
        if new_status not in LEGAL[self.status]:
            raise IllegalTransition(f"{self.status} -> {new_status}")
        self.status, self.updated_at = new_status, at
        self.applied.add(event_id)
        if new_status == "in_transit":
            return [ShipmentDispatched(self.shipment_id, self.tenant_id, at)]
        if new_status == "delivered":
            return [ShipmentDelivered(self.shipment_id, self.tenant_id, at)]
        return []
