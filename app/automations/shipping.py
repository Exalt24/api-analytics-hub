"""A shipped order followed through: registered with 17TRACK, told to Klaviyo, given a ClickUp task (app/orchestration/ship_flow.py), and kept current by both webhooks.

An order arrives from a person (POST /api/shipments) or from Shopify's fulfillment webhook. What the flow has finished is kept in the row's `state`, so a run that
stopped half way is run again by the clock without repeating a step. `lease_until` lets one run at a time touch an order.
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Mapping

from app.automations import tools
from app.orchestration.ship_flow import FlowState, Shipment, ShipFlow

log = logging.getLogger("hub")

#: Failed runs after which the clock stops trying an order. A person saving it again starts the count over.
MAX_ATTEMPTS = 8


class Busy(RuntimeError):
    """Another run holds this order; the caller asks again."""


def from_fulfillment(body: Mapping[str, Any]) -> dict[str, Any] | None:
    """The order to follow from a Shopify fulfillment webhook body, or None when it carries no tracking number."""
    number = str(body.get("tracking_number") or "").strip() or next((str(n).strip() for n in body.get("tracking_numbers") or [] if n), "")
    order_id = str(body.get("order_id") or "").strip()
    if not number or not order_id or str(body.get("status") or "") == "cancelled":
        return None
    lines = [line for line in body.get("line_items") or [] if isinstance(line, dict)]
    return {"order_id": order_id[:64], "tracking_number": number[:64], "email": str(body.get("email") or "").strip()[:254] or None, "carrier": None,
            "value": None, "currency": None, "items": [str(line.get("title") or "")[:120] for line in lines][:50], "shipped_at": str(body.get("created_at") or "") or None}


async def save(app_db, tenant_id: str, order: Mapping[str, Any]) -> bool:
    """Keep the order as typed or delivered. True when there is something to run: it is new, its number changed, or it has not finished."""
    async with app_db.tenant(tenant_id) as conn:
        before = await conn.fetchrow("select tracking_number, status from shipment where order_id = $1 for update", order["order_id"])
        if before is not None and before["tracking_number"] == order["tracking_number"] and before["status"] not in ("pending", "failed"):
            return False
        await conn.execute(
            "insert into shipment (tenant_id, order_id, tracking_number, carrier, email, value, currency, items, shipped_at) "
            "values ($1::uuid, $2, $3, $4, $5, $6::text::numeric, $7, $8::jsonb, $9) "
            "on conflict (tenant_id, order_id) do update set tracking_number = excluded.tracking_number, carrier = excluded.carrier, "
            "email = coalesce(excluded.email, shipment.email), status = 'pending', note = null, attempts = 0, updated_at = now()",
            tenant_id, order["order_id"], order["tracking_number"], order.get("carrier"), order.get("email"),
            None if order.get("value") is None else str(order["value"]), order.get("currency"), json.dumps(order.get("items") or []), order.get("shipped_at"),
        )
    return True


async def _claim(app_db, tenant_id: str, order_id: str):
    async with app_db.tenant(tenant_id) as conn:
        row = await conn.fetchrow(
            "update shipment set lease_until = now() + interval '3 minutes' where order_id = $1 and (lease_until is null or lease_until < now()) returning *", order_id)
        if row is None and await conn.fetchval("select 1 from shipment where order_id = $1", order_id):
            raise Busy("that order is being worked on")
    return row


async def _flow(worker_db, tenant_id: str, order_id: str, state: dict[str, Any]) -> tuple[ShipFlow, list[Any]]:
    track = await tools.need(worker_db, tenant_id, "track17")
    clickup = await tools.need(worker_db, tenant_id, "clickup")
    klaviyo = await tools.load(worker_db, tenant_id, "klaviyo")
    clients = [track.client(), clickup.client(), klaviyo.client() if klaviyo else None]
    held = FlowState()
    held.orders[order_id] = state
    return ShipFlow(clients[0], clients[2], clients[1], clickup_list_id=clickup.values["list_id"], state=held), [c for c in clients if c is not None]


async def run(app_db, worker_db, tenant_id: str, order_id: str) -> dict[str, Any] | None:
    """One run of the flow for one order. Returns what it did, or None for an order that is not there. A failed step is written on the row, never raised."""
    row = await _claim(app_db, tenant_id, order_id)
    if row is None:
        return None
    state = json.loads(row["state"])
    status, note, attempted, clients = "pending", None, 0, []
    done: dict[str, Any] = {}
    try:
        flow, clients = await _flow(worker_db, tenant_id, order_id, state)
        shipment = Shipment(order_id, row["tracking_number"], email=row["email"], carrier=row["carrier"], value=None if row["value"] is None else float(row["value"]),
                            currency=row["currency"], items=json.loads(row["items"]), shipped_at_iso=row["shipped_at"])
        result = await asyncio.to_thread(flow.order_shipped, shipment)
        status = "needs_fix" if result.problem else "tracking"
        note = result.problem or "; ".join(result.skipped) or None
        done = {"registered": result.registered, "klaviyo_sent": result.klaviyo_sent, "task_id": result.task_id, "task_created": result.task_created,
                "problem": result.problem, "skipped": result.skipped}
    except tools.NotConnected as exc:
        note = "Waiting: connect 17TRACK and ClickUp. %s" % exc
    except Exception as exc:  # noqa: BLE001  whatever the vendor or the network did, the finished steps are kept and the clock tries again
        log.warning("shipment run failed", extra={"event": "shipment_failed"})
        attempted, note = 1, "%s: %s" % (type(exc).__name__, exc)
    finally:
        for client in clients:
            client.close()
        async with app_db.tenant(tenant_id) as conn:
            status = await conn.fetchval(
                "update shipment set state = $2::jsonb, lease_until = null, updated_at = now(), note = $3, attempts = attempts + $4::int, "
                "status = case when $5 = 'pending' and attempts + $4::int >= $6 then 'failed' else $5 end where order_id = $1 returning status",
                order_id, json.dumps(state), None if note is None else note[:400], attempted, status, MAX_ATTEMPTS)
    return {"order_id": order_id, "status": status, "note": note, **done}


async def on_tracking(app_db, worker_db, tenant_id: str, event: Mapping[str, Any]) -> str:
    """One parsed 17TRACK notification. Raises when a step failed, so the webhook answers 500 and 17TRACK pushes again."""
    async with app_db.tenant(tenant_id) as conn:
        order_id = await conn.fetchval("select order_id from shipment where order_id = $1 or tracking_number = $2 order by (order_id = $1) desc limit 1",
                                       str(event.get("tag") or ""), event["number"])
    if order_id is None:
        return "unknown_order"
    row = await _claim(app_db, tenant_id, order_id)
    state = json.loads(row["state"])
    if state.get("tracking_number") != event["number"]:
        async with app_db.tenant(tenant_id) as conn:
            await conn.execute("update shipment set lease_until = null where order_id = $1", order_id)
        return "ignored"  # a push for a number that was since corrected
    outcome, clients = "failed", []
    try:
        flow, clients = await _flow(worker_db, tenant_id, order_id, state)
        outcome = await asyncio.to_thread(flow.on_tracking_event, {**event, "tag": order_id})
    finally:
        for client in clients:
            client.close()
        async with app_db.tenant(tenant_id) as conn:
            await conn.execute(
                "update shipment set state = $2::jsonb, lease_until = null, updated_at = now(), "
                "tracking_status = case when $3 in ('delivered', 'problem', 'stopped', 'ignored') then $4 else tracking_status end, "
                "status = case when $3 in ('delivered', 'problem', 'stopped') then $3 else status end, "
                "delivered_at = case when $3 = 'delivered' then coalesce(delivered_at, now()) else delivered_at end where order_id = $1",
                order_id, json.dumps(state), outcome, event.get("status"))
    return outcome


async def on_task_event(app_db, tenant_id: str, event: Mapping[str, Any]) -> bool:
    """A ClickUp delivery about a task: keep the task's status beside its order. True when an order has that task."""
    task_id, kind = str(event.get("task_id") or ""), event.get("event")
    status = "deleted" if kind == "taskDeleted" else None
    for item in event.get("history_items") or []:
        after = item.get("after") if isinstance(item, dict) and item.get("field") == "status" else None
        if isinstance(after, dict) and after.get("status"):
            status = str(after["status"])[:60]
    if not task_id or status is None:
        return False
    async with app_db.tenant(tenant_id) as conn:
        return bool(await conn.fetchval("update shipment set task_status = $2, updated_at = now() where state ->> 'task_id' = $1 returning 1", task_id, status))


async def listed(app_db, tenant_id: str) -> list[dict[str, Any]]:
    async with app_db.tenant(tenant_id) as conn:
        rows = await conn.fetch("select order_id, tracking_number, status, tracking_status, note, task_status, state ->> 'task_id' as task_id, "
                                "coalesce((state ->> 'klaviyo_sent')::boolean, false) as customer_told, delivered_at, updated_at from shipment order by updated_at desc limit 100")
    return [{**dict(r), "delivered_at": r["delivered_at"] and r["delivered_at"].isoformat(), "updated_at": r["updated_at"].isoformat()} for r in rows]


async def retry_pending(app_db, worker_db, limit: int = 20) -> int:
    """The clock's turn: orders that did not finish, a minute or more after the last try."""
    async with worker_db.unscoped() as conn:
        rows = await conn.fetch("select tenant_id, order_id from shipment where status = 'pending' and updated_at < now() - interval '1 minute' "
                                "and (lease_until is null or lease_until < now()) order by updated_at limit $1", limit)
    for row in rows:
        try:
            await run(app_db, worker_db, str(row["tenant_id"]), row["order_id"])
        except Busy:
            continue
    return len(rows)
