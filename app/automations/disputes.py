"""The dispute desk of each connected Shopify store (app/orchestration/dispute_desk.py): what is due first, and what the evidence packet still lacks.

A person asks for the first read; from then on the clock reads the store again. The read is GraphQL through the store's own stored token. What the hub already
holds about an order (its tracking numbers and delivery, from `shipment`) goes into the packet with what a person typed. Nothing is submitted to Shopify.
"""
from __future__ import annotations

import dataclasses
import json
import logging
from datetime import datetime, timezone
from typing import Any

from app.connectors.stored import keep_rotated
from app.orchestration.dispute_desk import OrderFacts, build_desk, evidence_packet, EVIDENCE
from app.orchestration.shopify_risk import Dispute, read_disputes

log = logging.getLogger("hub")

#: Hours between two reads of one store by the clock.
EVERY_HOURS = 6
#: What a person may add about an order. The other facts come from the shipments the hub follows.
TYPED_FACTS = ("ordered_at", "delivered_at", "avs_result", "cvv_result", "customer_ip", "refunded_total", "customer_messages", "policy_url")


class Refused(RuntimeError):
    """This cannot be done as asked. The message is for the person."""


async def refresh(app_db, worker_db, connector_for, tenant_id: str, connection_id: str) -> dict[str, Any]:
    """Read one store's disputes and keep them. A refusal is kept beside the store (a missing scope is the usual one) and returned, not raised."""
    async with app_db.tenant(tenant_id) as conn:
        store = await conn.fetchrow("select external_account from platform_connection where id = $1::uuid and platform = 'shopify' and status = 'active'", connection_id)
    if store is None:
        raise LookupError("no such store")
    problem, found, connector = None, [], None
    try:
        connector = await connector_for(tenant_id, connection_id)
        found = await read_disputes(connector)
    except Exception as exc:  # noqa: BLE001  whatever it was, the store is listed with it
        log.warning("disputes not read", extra={"event": "disputes_not_read"})
        problem = ("%s: %s" % (type(exc).__name__, exc))[:300]
    finally:
        if connector is not None:
            await keep_rotated(worker_db, tenant_id, connection_id, connector)
            await connector.aclose()
    async with app_db.tenant(tenant_id) as conn:
        for d in found:
            await conn.execute(
                "insert into shopify_dispute (connection_id, dispute_id, tenant_id, order_id, type, status, amount, currency, initiated_at, evidence_due_by, finalized_on, reason) "
                "values ($1::uuid, $2, $3::uuid, $4, $5, $6, $7, $8, $9, $10, $11, $12) on conflict (connection_id, dispute_id) do update set "
                "type = excluded.type, status = excluded.status, amount = excluded.amount, currency = excluded.currency, evidence_due_by = excluded.evidence_due_by, "
                "finalized_on = excluded.finalized_on, reason = excluded.reason, order_id = excluded.order_id, refreshed_at = now()",
                connection_id, d.id, tenant_id, d.order_id, d.type, d.status, d.amount, d.currency, d.initiated_at, d.evidence_due_by, d.finalized_on, d.reason)
        await conn.execute(
            "insert into shopify_dispute_read (connection_id, tenant_id, read_at, problem) values ($1::uuid, $2::uuid, case when $3::text is null then now() end, $3) "
            "on conflict (connection_id) do update set tried_at = now(), problem = excluded.problem, read_at = coalesce(excluded.read_at, shopify_dispute_read.read_at)",
            connection_id, tenant_id, problem)
    return {"connection_id": connection_id, "store": store["external_account"], "read": len(found), "problem": problem}


def _facts(typed: dict[str, Any], shipment) -> OrderFacts:
    values = {k: typed[k] for k in TYPED_FACTS if typed.get(k) not in (None, "")}
    if shipment is not None:
        values["tracking_numbers"] = (shipment["tracking_number"],)
        if shipment["delivered_at"] is not None:
            values.setdefault("delivered_at", shipment["delivered_at"].isoformat())
    return OrderFacts(**values)


async def desk(app_db, tenant_id: str) -> dict[str, Any]:
    """The queue, the figures and each open dispute's packet, from what was last read."""
    async with app_db.tenant(tenant_id) as conn:
        rows = await conn.fetch("select d.*, c.external_account as store from shopify_dispute d join platform_connection c on c.id = d.connection_id")
        stores = await conn.fetch(
            "select c.id, c.external_account as store, r.read_at, r.problem from platform_connection c "
            "left join shopify_dispute_read r on r.connection_id = c.id where c.platform = 'shopify' and c.status = 'active' order by c.external_account")
        shipments = {r["order_id"]: r for r in await conn.fetch("select order_id, tracking_number, delivered_at from shipment")}
    disputes, by_id = [], {}
    for r in rows:
        d = Dispute(id=r["dispute_id"], order_id=r["order_id"], type=r["type"], status=r["status"], amount=r["amount"], currency=r["currency"],
                    initiated_at=r["initiated_at"], evidence_due_by=r["evidence_due_by"], finalized_on=r["finalized_on"], reason=r["reason"])
        disputes.append(d)
        by_id[d.id] = r
    built = build_desk(disputes, now=datetime.now(timezone.utc))
    queue = []
    for item in built.queue:
        d, row = item.dispute, by_id[item.dispute.id]
        order = str(d.order_id or "").rsplit("/", 1)[-1]
        facts = _facts(json.loads(row["facts"]), shipments.get(order))
        packet = evidence_packet(d, facts)
        queue.append({"connection_id": str(row["connection_id"]), "store": row["store"], "dispute_id": d.id, "order_id": order, "reason": packet.reason, "amount": d.amount,
                      "currency": d.currency, "evidence_due_by": d.evidence_due_by, "bucket": item.bucket, "hours_left": item.hours_left, "ready": packet.ready,
                      "contact_customer_first": packet.contact_customer_first, "have": list(packet.have), "missing": list(packet.missing),
                      "facts": {k: v for k, v in dataclasses.asdict(facts).items() if v not in (None, "", 0, ())}})
    return {"queue": queue, "stats": dataclasses.asdict(built.stats), "unrecognised": [d.status for d in built.unrecognised], "evidence": EVIDENCE,
            "stores": [{"connection_id": str(s["id"]), "store": s["store"], "read_at": s["read_at"] and s["read_at"].isoformat(), "problem": s["problem"]} for s in stores]}


async def add_facts(app_db, tenant_id: str, connection_id: str, dispute_id: str, facts: dict[str, Any]) -> None:
    unknown = sorted(set(facts) - set(TYPED_FACTS))
    if unknown:
        raise Refused("Unknown fact: %s." % ", ".join(unknown))
    for key in ("refunded_total", "customer_messages"):
        if key in facts and (isinstance(facts[key], bool) or not isinstance(facts[key], int) or facts[key] < 0):
            raise Refused("%s is a whole number." % key)
    if any(not isinstance(v, (str, int)) or len(str(v)) > 500 for v in facts.values()):
        raise Refused("A fact is a short piece of text or a number.")
    async with app_db.tenant(tenant_id) as conn:
        if not await conn.fetchval("update shopify_dispute set facts = facts || $3::jsonb where connection_id = $1::uuid and dispute_id = $2 returning 1",
                                   connection_id, dispute_id, json.dumps(facts)):
            raise LookupError("no such dispute")


async def refresh_due(app_db, worker_db, connector_for, limit: int = 5) -> int:
    """The clock's turn: stores a person has had read once, not tried for `EVERY_HOURS`."""
    async with worker_db.unscoped() as conn:
        rows = await conn.fetch("select connection_id, tenant_id from shopify_dispute_read where tried_at < now() - make_interval(hours => $1) order by tried_at limit $2",
                                EVERY_HOURS, limit)
    for row in rows:
        try:
            await refresh(app_db, worker_db, connector_for, str(row["tenant_id"]), str(row["connection_id"]))
        except LookupError:
            async with app_db.tenant(str(row["tenant_id"])) as conn:
                await conn.execute("update shopify_dispute_read set tried_at = now() where connection_id = $1", row["connection_id"])
    return len(rows)
