"""A paid order joined back to the visit that led to it.

The store's snippet puts the visitor's id on the cart once they have said yes, Shopify copies cart attributes onto the order, and the paid webhook brings the order
here. The sale is stored as a `purchase` event for that visitor, so attribution can credit the ad they arrived through. An order with no id is still a sale: it is
stored under the order's own number and reads as unattributed.
"""
from __future__ import annotations

from datetime import datetime

from app.connectors.common import minor_units
from app.events.model import ANON_ID_RE

#: Cart attribute names the snippet writes. The underscore keeps them off the checkout page.
ID_ATTRIBUTE = "_hub_id"
CONSENT_ATTRIBUTE = "_hub_consent"

INSERT = """
    insert into tracked_event (tenant_id, event_id, name, anonymous_id, occurred_at, channel, value_minor, currency, props)
    values ($1::uuid, $2, 'purchase', $3, $4, 'direct', $5, $6, $7::jsonb)
    on conflict (tenant_id, event_id) do nothing
"""


def _listed(value) -> list:
    return value if isinstance(value, list) else []


def attributes(order: dict) -> dict[str, str]:
    """What the snippet wrote on the order. "Buy it now" skips the cart and keeps only line item properties, so both are read, the cart's winning."""
    sets = [line.get("properties") for line in _listed(order.get("line_items")) if isinstance(line, dict)] + [order.get("note_attributes")]
    return {str(a.get("name")): str(a.get("value") or "") for found in sets for a in _listed(found) if isinstance(a, dict)}


def visitor_of(order: dict) -> str | None:
    """The id the visitor's browser carried, if the order has a well formed one."""
    found = attributes(order).get(ID_ATTRIBUTE, "")
    return found if ANON_ID_RE.match(found) else None


def said_no(order: dict) -> bool:
    return attributes(order).get(CONSENT_ATTRIBUTE) == "denied"


async def record(db, tenant_id: str, order: dict) -> str | None:
    """Store the sale for one tenant. Returns Meta's click cookie value for the visitor's last Facebook click, when there is one."""
    order_id, currency = order.get("id"), str(order.get("currency") or "").upper()
    if not order_id or len(currency) != 3:
        return None
    try:
        value = minor_units(order.get("total_price"), currency, "order total")
        at = datetime.fromisoformat(str(order.get("processed_at") or order.get("created_at")).replace("Z", "+00:00"))
    except Exception:  # noqa: BLE001  an order without a readable total or time cannot be a purchase event; the sync still counts it
        return None
    visitor = visitor_of(order)
    async with db.tenant(tenant_id) as conn:
        await conn.execute(INSERT, tenant_id, f"purchase-{order_id:0>11}", visitor or f"order-{order_id:0>11}", at, value, currency,
                           '{"source": "shopify_webhook", "test": %s}' % ("true" if order.get("test") else "false"))
        if not visitor:
            return None
        click = await conn.fetchrow(
            "select click_id, occurred_at from tracked_event where anonymous_id = $1 and click_id_kind = 'fbclid' and occurred_at <= $2 order by occurred_at desc limit 1",
            visitor, at,
        )
    return f"fb.1.{int(click['occurred_at'].timestamp() * 1000)}.{click['click_id']}" if click else None
