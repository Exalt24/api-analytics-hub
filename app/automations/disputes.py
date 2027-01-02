"""The dispute desk of each connected Shopify store (app/orchestration/dispute_desk.py): what is due first, and what the evidence packet still lacks.

A person asks for the first read; from then on the clock reads the store again. The read is GraphQL through the store's own stored token. What the hub already
holds about an order (its tracking numbers and delivery, from `shipment`) goes into the packet with what a person typed. Nothing is submitted to Shopify.
"""
from __future__ import annotations

import dataclasses
import ipaddress
import json
import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlsplit

from app.automations.words import again, why
from app.connectors.stored import keep_rotated
from app.orchestration.dispute_desk import OrderFacts, build_desk, evidence_packet, EVIDENCE
from app.orchestration.shopify_risk import Dispute, read_disputes

log = logging.getLogger("hub")

#: Hours between two reads of one store by the clock.
EVERY_HOURS = 6
#: What a person may add about an order. The other facts come from the shipments the hub follows.
TYPED_FACTS = ("ordered_at", "delivered_at", "avs_result", "cvv_result", "customer_ip", "refunded_total", "customer_messages", "policy_url")
#: The name a person reads each typed fact under, the same as on the form.
LABELS = {"ordered_at": "Order date", "delivered_at": "Delivery date", "avs_result": "Address check result", "cvv_result": "Security code result",
          "customer_ip": "Customer IP address", "refunded_total": "Refunded", "customer_messages": "Number of messages with the customer", "policy_url": "Policy link"}


class Refused(RuntimeError):
    """This cannot be done as asked. The message is for the person."""


class Stale(RuntimeError):
    """Someone else changed it since it was shown. The message is for the person."""


def _wrong(key: str, value: Any) -> str | None:
    """Why this cannot be that fact, or None. A date that is not a date must not count as proof that there is one."""
    label = LABELS[key]
    whole = isinstance(value, int) and not isinstance(value, bool) and value >= 0
    if key == "refunded_total":
        return None if whole else "%s: write an amount of money, not a fraction of a cent." % label
    if key == "customer_messages":
        return None if whole else "%s: write a whole number." % label
    if not isinstance(value, str) or len(value) > 500:
        return "%s: write a short piece of text." % label
    if key in ("ordered_at", "delivered_at"):
        try:
            day = date.fromisoformat(value) if len(value) == 10 else datetime.fromisoformat(value.replace("Z", "+00:00")).date()
        except ValueError:
            return "%s: write a date, like 2026-12-24." % label
        # a day ahead of UTC is today somewhere
        return "%s: that day has not come yet." % label if day > datetime.now(timezone.utc).date() + timedelta(days=1) else None
    if key == "customer_ip":
        try:
            ipaddress.ip_address(value)
        except ValueError:
            return "%s: write an IP address, like 203.0.113.7." % label
    if key == "policy_url":
        parts = urlsplit(value)
        if parts.scheme not in ("http", "https") or "." not in parts.netloc or re.search(r"\s", value):
            return "%s: write a web address that starts with https://." % label
    return None


def _clash(held: dict[str, Any], typed: dict[str, Any], order_total: int | None) -> str | None:
    """Why what is being typed contradicts the order or the other facts. Only a fact typed now is judged, so an older slip does not block the rest."""
    if ("ordered_at" in typed or "delivered_at" in typed) and held.get("ordered_at") and held.get("delivered_at") and str(held["delivered_at"])[:10] < str(held["ordered_at"])[:10]:
        return "%s: it is before the order date." % LABELS["delivered_at"]
    if order_total is not None and typed.get("refunded_total", 0) > order_total:
        return "%s: that is more than the whole order." % LABELS["refunded_total"]
    return None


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
        problem = (why("Shopify", exc) + again(exc))[:300]  # `refresh_due` reads a failed store again
    finally:
        if connector is not None:
            await keep_rotated(worker_db, tenant_id, connection_id, connector)
            await connector.aclose()
    async with app_db.tenant(tenant_id) as conn:
        for d in found:
            await conn.execute(
                "insert into shopify_dispute (connection_id, dispute_id, tenant_id, order_id, type, status, amount, currency, initiated_at, evidence_due_by, finalized_on, reason, order_name, order_total) "
                "values ($1::uuid, $2, $3::uuid, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14) on conflict (connection_id, dispute_id) do update set order_name = excluded.order_name, "
                "type = excluded.type, status = excluded.status, amount = excluded.amount, currency = excluded.currency, evidence_due_by = excluded.evidence_due_by, "
                "finalized_on = excluded.finalized_on, reason = excluded.reason, order_id = excluded.order_id, order_total = excluded.order_total, refreshed_at = now()",
                connection_id, d.id, tenant_id, d.order_id, d.type, d.status, d.amount, d.currency, d.initiated_at, d.evidence_due_by, d.finalized_on, d.reason, d.order_name, d.order_total)
        await conn.execute(
            "insert into shopify_dispute_read (connection_id, tenant_id, read_at, problem) values ($1::uuid, $2::uuid, case when $3::text is null then now() end, $3) "
            "on conflict (connection_id) do update set tried_at = now(), problem = excluded.problem, read_at = coalesce(excluded.read_at, shopify_dispute_read.read_at)",
            connection_id, tenant_id, problem)
    return {"connection_id": connection_id, "store": store["external_account"], "read": len(found), "problem": problem}


def _facts(typed: dict[str, Any], shipments) -> OrderFacts:
    values = {k: typed[k] for k in TYPED_FACTS if typed.get(k) not in (None, "") and not _wrong(k, typed[k])}
    if shipments:
        values["tracking_numbers"] = tuple(dict.fromkeys(s["tracking_number"] for s in shipments))
        # one parcel of two delivered is not proof that the order arrived
        if all(s["delivered_at"] is not None for s in shipments):
            values["delivery_reported"] = max(s["delivered_at"] for s in shipments).isoformat()
    return OrderFacts(**values)


def _bare(order: str | None) -> str:
    """An order number as it is compared: no "#", no parcel suffix, one case."""
    return re.sub(r"\.\d+$", "", str(order or "").strip().lstrip("#")).lower()


def _parcels(shipments, order_id: str, name: str | None, several_stores: bool = False) -> list:
    """The shipments followed for this order. One Shopify sent carries the order's id, which no two stores share, and is matched by nothing else. One a person typed
    carries the order number alone: with several stores that could be any store's order, so it is not taken as proof."""
    wanted = {_bare(order_id), _bare(name)} - {""}

    def ours(s) -> bool:
        if order_id and (s["shop_order_id"] == order_id or (not s["shop_order_id"] and _bare(s["order_id"]) == _bare(order_id))):
            return True
        return not several_stores and (not s["shop_order_id"] or not order_id) and _bare(s["order_id"]) in wanted

    return [s for s in shipments if ours(s)]


def _dispute(r) -> Dispute:
    return Dispute(id=r["dispute_id"], order_id=r["order_id"], type=r["type"], status=r["status"], amount=r["amount"], currency=r["currency"],
                   initiated_at=r["initiated_at"], evidence_due_by=r["evidence_due_by"], finalized_on=r["finalized_on"], reason=r["reason"], order_name=r["order_name"])


async def desk(app_db, tenant_id: str) -> dict[str, Any]:
    """The queue, the figures and each open dispute's packet, from what was last read. `others` are the disputes counted in the figures and not waiting for
    evidence: under review or decided. `left` are a disconnected store's disputes whose date for evidence is still ahead."""
    async with app_db.tenant(tenant_id) as conn:
        # an open one of a store that is disconnected cannot be read or answered here again; a decided one stays in the history
        rows = await conn.fetch("select d.*, c.external_account as store from shopify_dispute d join platform_connection c on c.id = d.connection_id "
                                "where c.status = 'active' or d.finalized_on is not null")
        # one of a disconnected store cannot be answered from here, and its date does not go away with the store: said until that date, and not after
        abandoned = await conn.fetch("select d.*, c.external_account as store from shopify_dispute d join platform_connection c on c.id = d.connection_id "
                                     "where c.status <> 'active' and d.finalized_on is null")
        stores = await conn.fetch(
            "select c.id, c.external_account as store, r.read_at, r.problem from platform_connection c "
            "left join shopify_dispute_read r on r.connection_id = c.id where c.platform = 'shopify' and c.status = 'active' order by c.external_account")
        shipments = await conn.fetch("select order_id, shop_order_id, tracking_number, delivered_at from shipment where removed_at is null order by order_id")
    disputes, by_id = [], {}
    for r in rows:
        d = _dispute(r)
        disputes.append(d)
        by_id[d.id] = r
    built = build_desk(disputes, now=datetime.now(timezone.utc))
    gone = {r["dispute_id"]: r for r in abandoned}
    still = build_desk([_dispute(r) for r in abandoned], now=datetime.now(timezone.utc))
    left = [{"connection_id": str(gone[i.dispute.id]["connection_id"]), "store": gone[i.dispute.id]["store"], "dispute_id": i.dispute.id, "order_id": str(i.dispute.order_id or "").rsplit("/", 1)[-1],
             "order_name": i.dispute.order_name, "amount": i.dispute.amount, "currency": i.dispute.currency, "evidence_due_by": i.dispute.evidence_due_by, "bucket": i.bucket}
            for i in still.queue if i.hours_left is not None and i.hours_left >= 0]
    queue = []
    for item in built.queue:
        d, row = item.dispute, by_id[item.dispute.id]
        order = str(d.order_id or "").rsplit("/", 1)[-1]
        typed = {k: v for k, v in json.loads(row["facts"]).items() if k in TYPED_FACTS}
        facts = _facts(typed, _parcels(shipments, order, d.order_name, len(stores) > 1))
        packet = evidence_packet(d, facts)
        queue.append({"connection_id": str(row["connection_id"]), "store": row["store"], "dispute_id": d.id, "order_id": order, "order_name": d.order_name,
                      "reason": packet.reason, "amount": d.amount, "currency": d.currency, "evidence_due_by": d.evidence_due_by, "bucket": item.bucket,
                      "hours_left": item.hours_left, "contact_customer_first": packet.contact_customer_first, "have": list(packet.have),
                      "missing": list(packet.missing), "noted": list(packet.noted), "typed": typed,
                      "facts": {k: v for k, v in dataclasses.asdict(facts).items() if v not in (None, "", 0, ())}})
    waiting = {item.dispute.id for item in built.queue}
    rest = sorted((d for d in disputes if d.id not in waiting), key=lambda d: d.finalized_on or "", reverse=True)
    others = [{"connection_id": str(by_id[d.id]["connection_id"]), "store": by_id[d.id]["store"], "dispute_id": d.id, "order_id": str(d.order_id or "").rsplit("/", 1)[-1],
               "order_name": d.order_name, "status": d.status, "reason": d.reason, "amount": d.amount, "currency": d.currency, "finalized_on": d.finalized_on}
              for d in sorted(rest, key=lambda d: d.status != "UNDER_REVIEW")]
    return {"queue": queue, "left": left, "others": others, "stats": dataclasses.asdict(built.stats), "unrecognised": [d.status for d in built.unrecognised], "evidence": EVIDENCE,
            "stores": [{"connection_id": str(s["id"]), "store": s["store"], "read_at": s["read_at"] and s["read_at"].isoformat(), "problem": s["problem"]} for s in stores]}


async def add_facts(app_db, tenant_id: str, connection_id: str, dispute_id: str, facts: dict[str, Any], was: dict[str, Any] | None = None) -> None:
    """Keep what a person typed about an order. An empty value takes that fact away."""
    unknown = sorted(set(facts) - set(TYPED_FACTS))
    if unknown:
        raise Refused("Unknown fact: %s." % ", ".join(unknown))
    held = {k: v.strip() if isinstance(v, str) else v for k, v in facts.items()}
    gone = [k for k, v in held.items() if v in (None, "")]
    kept = {k: v for k, v in held.items() if k not in gone}
    for key, value in kept.items():
        wrong = _wrong(key, value)
        if wrong:
            raise Refused(wrong)
    async with app_db.tenant(tenant_id) as conn:
        row = await conn.fetchrow("select facts, order_total from shopify_dispute where connection_id = $1::uuid and dispute_id = $2 for update", connection_id, dispute_id)
        if row is None:
            raise LookupError("no such dispute")
        if was is not None:
            now = json.loads(row["facts"])
            for key in [*gone, *kept]:
                value = now.get(key, "")
                if value not in (was.get(key, ""), kept.get(key, "")):
                    raise Stale("%s was changed since you saw it, so nothing was saved. Check it and save again." % LABELS[key])
        clash = _clash({**{k: v for k, v in json.loads(row["facts"]).items() if k not in gone}, **kept}, kept, row["order_total"])
        if clash:
            raise Refused(clash)
        await conn.execute("update shopify_dispute set facts = (facts - $3::text[]) || $4::jsonb where connection_id = $1::uuid and dispute_id = $2",
                           connection_id, dispute_id, gone, json.dumps(kept))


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
