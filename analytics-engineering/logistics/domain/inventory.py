"""Inventory bounded context: the StockLedger aggregate, one per (tenant, sku, warehouse).

Invariants: on hand never goes below zero through a pick (only an explicit adjustment may correct a count downward past it), a movement id counts once
however many times it is delivered, and quantities are whole numbers. It knows shipments only by id, as a string on a movement.
"""
from __future__ import annotations

from dataclasses import dataclass, field


class InsufficientStock(Exception):
    pass


@dataclass
class StockLedger:
    tenant_id: str
    sku: str
    warehouse: str
    on_hand: int = 0
    seen: set[str] = field(default_factory=set)

    def _once(self, movement_id: str) -> bool:
        if movement_id in self.seen:
            return False
        self.seen.add(movement_id)
        return True

    def receive(self, movement_id: str, qty: int) -> None:
        if qty <= 0:
            raise ValueError("a receipt is a positive quantity")
        if self._once(movement_id):
            self.on_hand += qty

    def pick(self, movement_id: str, qty: int, shipment_id: str) -> None:
        if qty <= 0:
            raise ValueError("a pick is a positive quantity")
        if movement_id in self.seen:
            return
        if qty > self.on_hand:
            raise InsufficientStock(f"{self.sku}: pick {qty} with {self.on_hand} on hand (shipment {shipment_id})")
        self._once(movement_id)
        self.on_hand -= qty

    def adjust(self, movement_id: str, delta: int) -> None:
        if self._once(movement_id):
            self.on_hand += delta
