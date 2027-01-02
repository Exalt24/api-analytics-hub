"""A shipped order followed through: registered with 17TRACK, told to Klaviyo and given a ClickUp task when those are connected (app/orchestration/ship_flow.py), and kept current by both webhooks.

An order arrives from a person (POST /api/shipments) or from Shopify's fulfillment webhook. What the flow has finished is kept in the row's `state`, so a run that
stopped half way is run again by the clock without repeating a step. `lease_until` lets one run at a time touch an order.

One order has one row however it is written: "2001", "#2001" and the fulfillment "#2001.1" are the same order. A second parcel of it gets a row of its own, under the
fulfillment's full name. A shipment a person removed is kept, hidden, with what it already sent.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping

from app import holds, outside
from app.automations import tools
from app.automations.words import Named, again, passing, why
from app.orchestration.ship_flow import PROBLEM_STATUSES, FlowState, Shipment, ShipFlow

log = logging.getLogger("hub")

#: Failed runs after which the clock stops trying an order that waiting cannot mend. A person saving it again starts the count over.
MAX_ATTEMPTS = 8
#: The same for a vendor that is down or asks us to slow down. The wait between two tries doubles from a minute up to LONGEST_WAIT, so this is three days.
MAX_OUTAGE_ATTEMPTS = 80
LONGEST_WAIT = 60
#: Hours without news after which 17TRACK is asked what a parcel is doing: it stops pushing a status after three tries, and never sends it again.
QUIET_HOURS = 6
#: Days after which a parcel with no news is left alone.
ASK_DAYS = 90
_UNHANDLED = "A tracking status could not be handled yet"
_PROMISE = ", and will be tried again."
#: Takes the place of that promise once the parcel is too old to be asked about.
_LEFT = ". The hub stopped asking about this parcel after %d days." % ASK_DAYS
#: A person deleted the number in 17TRACK, so no status can come. Only their press registers it again: it uses quota, and may undo what they meant to do.
_GONE = "17TRACK no longer holds this number, so no status will arrive. Press Try again to register it again."
_CANCELLED = "Shopify cancelled this fulfillment, so it is no longer followed."
_DROPPED = "This tracking number was taken off the order in Shopify, so it is no longer followed."
#: A task status is about one task: it goes when the order's task is forgotten or replaced. $2 is the new state.
_TASK_STATUS = "task_status = case when (state ->> 'task_id') is distinct from ($2::jsonb ->> 'task_id') then null else task_status end"
#: Added to the failure an order is given up on: the clock has stopped, so only a person starts it again.
_GIVEN_UP = " The hub stopped after %d tries: press Try again."
#: How many times in a row one run starts over because the order was changed while it ran; after that the clock takes it.
PASSES = 3
#: What a person reads after a save that met a run already going.
WAITS = "A run for this order is still going, so this is sent when it ends."
#: What a run sends. A row that no longer holds what the run read was changed by someone while it ran.
_SENT = ("tracking_number", "email", "carrier")


class Busy(RuntimeError):
    """Another run holds this order; the caller asks again."""


class Refused(RuntimeError):
    """This cannot be done as asked. The message is for the person."""


class Stale(RuntimeError):
    """The order was changed after the screen that asks for this one was drawn."""


#: What 17TRACK's refusal of a number means to the person who can fix it, by its class (app/orchestration/track17.py).
_PROBLEMS = {
    "needs_carrier": ("carrier", "17TRACK cannot tell which carrier this is. Add its carrier code on this order: type the carrier's name in the code box and pick it."),
    "invalid_number": ("number", "17TRACK says this is not a tracking number. Correct it on this order."),
    "needs_extra_field": ("field", "17TRACK needs one more detail for this carrier: %s"),
}


def _problem_words(problem: str) -> str:
    kind, _, message = problem.partition(": ")
    words = _PROBLEMS.get(kind, ("", problem))[1]
    return words % message if "%s" in words else words


def when(text: Any) -> datetime | None:
    """A time as Shopify writes it, or None when it is missing or unreadable."""
    try:
        found = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return found if found.tzinfo else None


def from_fulfillment(body: Mapping[str, Any]) -> dict[str, Any] | None:
    """The order to follow from a Shopify fulfillment webhook body, or None when it carries no tracking number."""
    number = str(body.get("tracking_number") or "").strip() or next((str(n).strip() for n in body.get("tracking_numbers") or [] if n), "")
    shop_order_id = str(body.get("order_id") or "").strip()
    if not number or not shop_order_id or str(body.get("status") or "") == "cancelled":
        return None
    # the fulfillment is named after the order as the shop writes it, "#1001.1"; the order's own id is a number nobody sees
    name = str(body.get("name") or "").strip()
    order_id = re.sub(r"\.\d+$", "", name) or shop_order_id
    listed = body.get("line_items")
    lines = [line for line in listed if isinstance(line, dict)] if isinstance(listed, list) else []
    return {"order_id": order_id[:64], "full_name": name[:64] or None, "shop_order_id": shop_order_id[:64], "shop_fulfillment_id": str(body.get("id") or "")[:64] or None,
            "tracking_number": number[:64], "email": str(body.get("email") or "").strip()[:254] or None, "carrier": None,
            "value": None, "currency": None, "items": [str(line.get("title") or "")[:120] for line in lines][:50], "shipped_at": str(body.get("created_at") or "") or None,
            "updated_at": when(body.get("updated_at"))}


def boxes(body: Mapping[str, Any]) -> list[dict[str, Any]]:
    """One parcel to follow for each tracking number of a fulfillment, so that a second box that is stuck or lost is raised like the first."""
    first = from_fulfillment(body)
    if first is None:
        return []
    listed = body.get("tracking_numbers")
    numbers = [first["tracking_number"], *(str(n).strip()[:64] for n in (listed if isinstance(listed, list) else []) if n)]
    found = [first]
    for at, number in enumerate([n for n in dict.fromkeys(numbers) if n][1:], start=2):
        found.append({**first, "tracking_number": number, "order_id": ("%s box %d" % (first["order_id"], at))[:64],
                      "full_name": ("%s box %d" % (first["full_name"] or first["order_id"], at))[:64],
                      "shop_fulfillment_id": first["shop_fulfillment_id"] and "%s:%d" % (first["shop_fulfillment_id"], at)})
    return found


def _plain(order_id: str) -> str:
    """An order number as it is compared: without the "#" the shop writes before it, in one case."""
    return order_id.strip().lstrip("#").lower()


_SAME_ORDER = "lower(ltrim(order_id, '#')) = $1"


async def _not_this_one(conn, row, order: Mapping[str, Any]) -> bool:
    """Whether a typed row is not to be taken for a store's parcel. It carries the order number alone, which each store of an account counts for itself, so with
    several stores it is the same order only when the tracking number or the address says so."""
    if row["shop_fulfillment_id"] or row["shop_order_id"] or row["tracking_number"] == order.get("tracking_number"):
        return False
    if row["email"] and order.get("email") and row["email"].lower() == order["email"].lower():
        return False
    return await conn.fetchval("select count(*) from platform_connection where platform = 'shopify' and status = 'active'") > 1


async def _existing(conn, order: Mapping[str, Any]):
    """The row this order or fulfillment already has, and the order id a new row would take."""
    wanted, fulfillment, shop = order["order_id"], order.get("shop_fulfillment_id"), order.get("shop_order_id")
    if fulfillment:
        row = await conn.fetchrow("select * from shipment where shop_fulfillment_id = $1 for update", fulfillment)
        if row is not None:
            return row, row["order_id"]
    row = await conn.fetchrow("select * from shipment where " + _SAME_ORDER + " order by (order_id = $2) desc limit 1 for update", _plain(wanted), wanted)
    if row is None and shop:
        # followed before under Shopify's own id: it takes the number the shop uses
        row = await conn.fetchrow("select * from shipment where order_id = $1 for update", shop)
        if row is not None:
            await conn.execute("update shipment set order_id = $2 where order_id = $1", shop, wanted)
            row = await conn.fetchrow("select * from shipment where order_id = $1", wanted)
    if row is not None and fulfillment and (row["shop_fulfillment_id"] not in (None, fulfillment) or await _not_this_one(conn, row, order)):
        # a second parcel of the same order, under the fulfillment's full name
        full = wanted = order.get("full_name") or "%s.%s" % (wanted, fulfillment)
        at = 1
        while True:
            row = await conn.fetchrow("select * from shipment where " + _SAME_ORDER + " for update", _plain(wanted))
            if row is None or (row["shop_fulfillment_id"] in (None, fulfillment) and not await _not_this_one(conn, row, order)):
                break
            # another store's order of the same number holds that name: writing over it would send its customer this parcel
            at += 1
            wanted = "%s (%d)" % (full[:58], at)
    return row, row["order_id"] if row is not None else wanted


async def save(app_db, tenant_id: str, order: Mapping[str, Any]) -> tuple[str, bool]:
    """Keep the order as typed or delivered. Returns the id it is kept under, and True when there is something to run: it is new, its number, email or carrier
    changed, a person follows it again after removing it, or it has not finished."""
    if not _plain(order["order_id"]):
        raise Refused("Give the order number.")
    typed = not order.get("shop_fulfillment_id")
    number, email, carrier = order["tracking_number"], order.get("email"), order.get("carrier")
    async with app_db.tenant(tenant_id) as conn:
        await conn.execute("select pg_advisory_xact_lock(hashtextextended($1, 0))", "shipment:%s:%s" % (tenant_id, _plain(order["order_id"])))
        row, order_id = await _existing(conn, order)
        # a save from a screen that still lists a removed order would follow it again, and could write to its customer
        if order.get("was") and row is not None and row["removed_at"] is not None:
            raise Stale("Order %s was removed since you saw it, so nothing was saved. To follow it again, add it under Follow an order." % order_id)
        if order.get("was") and row is not None and row["tracking_number"] != order["was"]:
            raise Stale("Order %s was changed since you saw it. Check it and save again." % order_id)
        # typed into "Follow an order" for an order already on the list: a mistyped order number or a second parcel would wipe the first one's record
        if typed and not order.get("was") and row is not None and row["removed_at"] is None and row["tracking_number"] != number:
            raise Stale("Order %s is already followed with number %s. To change it, use Edit on its row." % (order_id, row["tracking_number"]))
        if row is not None:
            said = order.get("updated_at")
            if not typed and said is not None and row["shop_updated_at"] is not None and said < row["shop_updated_at"]:
                return order_id, False  # an older message sent again after a newer one: what it says has been corrected since
            if not typed:
                # Shopify repeats the number it holds with every update: only a number it has not given before replaces what a person corrected
                if row["shop_tracking_number"] == number:
                    number = row["tracking_number"]
                if row["email"]:
                    email = None
            await conn.execute("update shipment set shop_order_id = coalesce($2, shop_order_id), shop_fulfillment_id = coalesce($3, shop_fulfillment_id), "
                               "shop_tracking_number = coalesce($4, shop_tracking_number), shop_updated_at = coalesce($5, shop_updated_at) where order_id = $1",
                               order_id, order.get("shop_order_id"), order.get("shop_fulfillment_id"), None if typed else order["tracking_number"], order.get("updated_at"))
            renumbered = row["tracking_number"] != number
            revived = row["removed_at"] is not None and (typed or renumbered)
            if row["removed_at"] is not None and not revived:
                return order_id, False
            changed = renumbered or (email is not None and email != row["email"]) or (carrier is not None and carrier != row["carrier"])
            # a number listed again after it was taken off is followed again
            if not changed and not revived and row["status"] not in ("pending", "failed") and not json.loads(row["state"]).get("dropped"):
                return order_id, False
        await conn.execute(
            "insert into shipment (tenant_id, order_id, tracking_number, carrier, email, value, currency, items, shipped_at, shop_order_id, shop_fulfillment_id, shop_tracking_number, shop_updated_at) "
            "values ($1::uuid, $2, $3, $4, $5, $6::text::numeric, $7, $8::jsonb, $9, $10, $11, $12, $13) "
            "on conflict (tenant_id, order_id) do update set tracking_number = excluded.tracking_number, state = shipment.state - 'cancelled' - 'dropped', "
            "carrier = coalesce(excluded.carrier, case when shipment.tracking_number = excluded.tracking_number then shipment.carrier end), "
            "email = coalesce(excluded.email, shipment.email), shop_updated_at = coalesce(excluded.shop_updated_at, shipment.shop_updated_at), status = 'pending', note = null, attempts = 0, removed_at = null, updated_at = now(), "
            "tracking_status = case when shipment.tracking_number = excluded.tracking_number then shipment.tracking_status end, "
            "delivered_at = case when shipment.tracking_number = excluded.tracking_number then shipment.delivered_at end",
            tenant_id, order_id, number, carrier, email,
            None if order.get("value") is None else str(order["value"]), order.get("currency"), json.dumps(order.get("items") or []), order.get("shipped_at"),
            order.get("shop_order_id"), order.get("shop_fulfillment_id"), None if typed else order["tracking_number"], order.get("updated_at"),
        )
    return order_id, True


#: The keys of a run's state that hold the customer's address.
_HOLDS_EMAIL = ("told_email", "email", "delivered_to", "telling", "telling_delivered")
#: Takes the address off a row. `erased` says the customer was told what `told_number` says, though the address is no longer here to compare.
_ERASE = "email = null, state = (state %s) || '{\"erased\": true}'::jsonb, updated_at = now()" % " ".join("- '%s'" % key for key in _HOLDS_EMAIL)
#: A run's state written back ($2): an address erased while it was at work stays erased.
_STATE = ("state = case when email is null and state ? 'erased' then ($2::jsonb %s) || '{\"erased\": true}'::jsonb else $2::jsonb end"
          % " ".join("- '%s'" % key for key in _HOLDS_EMAIL))


async def remove(app_db, tenant_id: str, order_id: str) -> None:
    """Stop following a shipment and erase the customer's address from it. The row is kept, so that following it again does not tell the customer twice."""
    async with app_db.tenant(tenant_id) as conn:
        if not await conn.fetchval("update shipment set removed_at = now(), " + _ERASE + " where order_id = $1 and removed_at is null returning 1", order_id):
            raise LookupError("That order is not followed.")


async def forget(app_db, tenant_id: str, shop_order_ids: list[str], email: str | None, every_shop_order: bool = False) -> None:
    """A customer, or a whole shop, is to be erased (Shopify's redact requests): the address goes from their orders. Order and tracking numbers stay."""
    async with app_db.tenant(tenant_id) as conn:
        await conn.execute("update shipment set " + _ERASE + " where shop_order_id = any($1::text[]) or ($2::text is not null and lower(email) = lower($2)) "
                           "or ($3 and shop_order_id is not null)", shop_order_ids, email, every_shop_order)


async def _claim(app_db, tenant_id: str, order_id: str):
    async with app_db.tenant(tenant_id) as conn:
        row = await conn.fetchrow(
            "update shipment set lease_until = now() + $2::text::interval where order_id = $1 and removed_at is null and (lease_until is null or lease_until < now()) returning *",
            order_id, holds.INTERVAL)
        if row is None and await conn.fetchval("select 1 from shipment where order_id = $1 and removed_at is null", order_id):
            raise Busy("that order is being worked on")
    return row


def _held(app_db, tenant_id: str, order_id: str):
    """Keeps the claim on an order for as long as the run that made it goes on."""

    async def renew() -> None:
        async with app_db.tenant(tenant_id) as conn:
            await conn.execute("update shipment set lease_until = now() + $2::text::interval where order_id = $1", order_id, holds.INTERVAL)

    return holds.keep(renew)


async def _flow(worker_db, tenant_id: str, order_id: str, state: dict[str, Any]) -> tuple[ShipFlow, list[Any]]:
    track = await tools.need(worker_db, tenant_id, "track17")
    clickup = await tools.load(worker_db, tenant_id, "clickup")
    klaviyo = await tools.load(worker_db, tenant_id, "klaviyo")
    clients = [Named("17TRACK", track.client()), Named("ClickUp", clickup.client()) if clickup else None, Named("Klaviyo", klaviyo.client()) if klaviyo else None]
    held = FlowState()
    held.orders[order_id] = state
    return ShipFlow(clients[0], clients[2], clients[1], clickup_list_id=clickup.values["list_id"] if clickup else "", state=held), [c for c in clients if c is not None]


async def run(app_db, worker_db, tenant_id: str, order_id: str) -> dict[str, Any] | None:
    """The flow for one order. Returns what it did, or None for an order that is not there. A failed step is written on the row, never raised.
    An order saved again while it was being run is run again at once, so the correction is sent by the run that held it."""
    done, changed = await _pass(app_db, worker_db, tenant_id, order_id)
    for _ in range(PASSES - 1):
        if not changed:
            break
        try:
            done, changed = await _pass(app_db, worker_db, tenant_id, order_id)
        except Busy:
            break
    return done


async def _pass(app_db, worker_db, tenant_id: str, order_id: str) -> tuple[dict[str, Any] | None, bool]:
    """One run of the flow over the order as it is now: what it did, and whether the order was changed while it ran."""
    row = await _claim(app_db, tenant_id, order_id)
    if row is None:
        return None, False
    state = json.loads(row["state"])
    status, note, attempted, clients, given_up, limit = "pending", None, 0, [], None, MAX_ATTEMPTS
    done: dict[str, Any] = {}
    changed = False
    beat = _held(app_db, tenant_id, order_id)
    try:
        flow, clients = await _flow(worker_db, tenant_id, order_id, state)
        shipment = Shipment(order_id, row["tracking_number"], email=row["email"], carrier=row["carrier"], value=None if row["value"] is None else float(row["value"]),
                            currency=row["currency"], items=json.loads(row["items"]), shipped_at_iso=row["shipped_at"])
        result = await outside.run("parcels", flow.order_shipped, shipment)
        status = "needs_fix" if result.problem else "tracking"
        note = (_problem_words(result.problem) if result.problem else "; ".join(result.skipped)) or None
        done = {"registered": result.registered, "klaviyo_sent": result.klaviyo_sent, "task_id": result.task_id, "task_created": result.task_created,
                "problem": result.problem, "skipped": result.skipped}
    except tools.NotConnected:
        note = "Waiting: an admin connects 17TRACK under Connected tools."
    except Exception as exc:  # noqa: BLE001  whatever the vendor or the network did, the finished steps are kept and the clock tries again
        log.warning("shipment run failed", extra={"event": "shipment_failed"})
        failed = why(getattr(exc, "vendor", "A connected tool"), exc)
        stopped = _GIVEN_UP % (row["attempts"] + 1)
        attempted, note, given_up = 1, failed + again(exc), failed[:400 - len(stopped)] + stopped
        limit = MAX_OUTAGE_ATTEMPTS if passing(exc) else MAX_ATTEMPTS
    finally:
        await holds.drop(beat)
        for client in clients:
            client.close()
        async with app_db.tenant(tenant_id) as conn:
            now = await conn.fetchrow("select tracking_number, email, carrier, status, note, tracking_status, delivered_at, state ->> 'cancelled' as cancelled "
                                      "from shipment where order_id = $1 for update", order_id)
            changed = any(now[key] != row[key] for key in _SENT)
            # news that arrived while this ran is not written over: a delivery or a failure 17TRACK pushed, and a cancellation Shopify sent
            if status == "tracking" and now["delivered_at"] is not None:
                status = "delivered"
            elif status == "tracking" and now["tracking_status"] in PROBLEM_STATUSES:
                status = "problem"
            if now["cancelled"] == "true" and not json.loads(row["state"]).get("cancelled"):
                state["cancelled"] = True
                await conn.execute("update shipment set " + _STATE + ", " + _TASK_STATUS + ", lease_until = null, updated_at = now() where order_id = $1", order_id, json.dumps(state))
                kept, changed = now, False
            elif changed:
                # saved again while this ran: what was done is kept, and what this run found is not said about what the row holds now
                await conn.execute("update shipment set " + _STATE + ", " + _TASK_STATUS + ", lease_until = null, updated_at = now() where order_id = $1", order_id, json.dumps(state))
                kept = now
            else:
                kept = await conn.fetchrow(
                    "update shipment set " + _STATE + ", " + _TASK_STATUS + ", lease_until = null, updated_at = now(), attempts = attempts + $4::int, "
                    "note = case when $5 = 'pending' and attempts + $4::int >= $6 then coalesce($7, $3) else $3 end, "
                    "status = case when $5 = 'pending' and attempts + $4::int >= $6 then 'failed' else $5 end where order_id = $1 returning status, note",
                    order_id, json.dumps(state), None if note is None else note[:400], attempted, status, limit, given_up)
        status, note = kept["status"], kept["note"]
    return {"order_id": order_id, "status": status, "note": note, **done}, changed


async def on_tracking(app_db, worker_db, tenant_id: str, event: Mapping[str, Any]) -> str:
    """One parsed 17TRACK notification. Raises when a step failed, so the webhook answers 500 and 17TRACK pushes again."""
    async with app_db.tenant(tenant_id) as conn:
        order_id = await conn.fetchval("select order_id from shipment where (order_id = $1 or tracking_number = $2) and removed_at is null order by (order_id = $1) desc limit 1",
                                       str(event.get("tag") or ""), event["number"])
    if order_id is None:
        return "unknown_order"
    row = await _claim(app_db, tenant_id, order_id)
    if row is None:
        return "unknown_order"
    state = json.loads(row["state"])
    if state.get("cancelled") or state.get("tracking_number") != event["number"] or row["tracking_number"] != event["number"]:
        async with app_db.tenant(tenant_id) as conn:
            await conn.execute("update shipment set lease_until = null where order_id = $1", order_id)
        return "ignored"  # a push for a number that was since corrected, or a fulfillment since cancelled
    outcome, clients, unhandled = "failed", [], None
    # said only where `ask_again` will come: a delivery or a failure it has not yet seen, on a parcel it still asks about. Read before the flow changes the state.
    newer = bool(state.get("status_at")) and (event.get("at") or "") > state["status_at"]
    asked_again = (row["status"] in ("tracking", "problem") and row["created_at"] > datetime.now(timezone.utc) - timedelta(days=ASK_DAYS)
                   and event.get("status") in ("Delivered", *PROBLEM_STATUSES) and (event.get("status") != row["tracking_status"] or newer))
    beat = _held(app_db, tenant_id, order_id)
    try:
        flow, clients = await _flow(worker_db, tenant_id, order_id, state)
        outcome = await outside.run("parcels", flow.on_tracking_event, {**event, "tag": order_id})
    except Exception as exc:
        unhandled = "%s%s %s" % (_UNHANDLED, _PROMISE if asked_again else ".", why(getattr(exc, "vendor", "A connected tool"), exc))
        raise
    finally:
        await holds.drop(beat)
        for client in clients:
            client.close()
        async with app_db.tenant(tenant_id) as conn:
            # the number may have been corrected while the news was being handled: it is then about a parcel the row no longer follows
            await conn.execute(
                "update shipment set " + _STATE + ", " + _TASK_STATUS + ", lease_until = null, updated_at = now(), "
                "tracking_status = case when tracking_number = $7 and $3 in ('delivered', 'problem', 'stopped', 'ignored') then $4 else tracking_status end, "
                "status = case when tracking_number <> $7 then status when $3 in ('delivered', 'problem', 'stopped') then $3 when $3 = 'late' then 'problem' else status end, "
                "delivered_at = case when tracking_number = $7 and $3 = 'delivered' then coalesce(delivered_at, now()) else delivered_at end, "
                "note = case when tracking_number <> $7 then note when $5::text is not null then $5 when starts_with(coalesce(note, ''), $6) then null else note end where order_id = $1",
                order_id, json.dumps(state), outcome, event.get("status"), None if unhandled is None else unhandled[:400], _UNHANDLED, event["number"])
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


_SHOWN = "select order_id, tracking_number, status, tracking_status, note, task_status, email, state, delivered_at, updated_at from shipment where removed_at is null and "
_NEWEST = "(select order_id from shipment where removed_at is null order by updated_at desc limit 100)"


async def older(app_db, tenant_id: str) -> bool:
    """Whether `listed` leaves any delivered order out."""
    async with app_db.tenant(tenant_id) as conn:
        return bool(await conn.fetchval("select exists(select 1 from shipment where removed_at is null and status = 'delivered' and order_id not in " + _NEWEST + ")"))


async def listed(app_db, tenant_id: str, find: str = "") -> list[dict[str, Any]]:
    """The orders followed, or those whose order or tracking number holds `find`. `customer_told` is true only when the customer has the number and address the row
    holds now; `told_number` is what they last heard."""
    async with app_db.tenant(tenant_id) as conn:
        if find:
            rows = await conn.fetch(_SHOWN + "(position(lower($1) in lower(order_id)) > 0 or position(lower($1) in lower(tracking_number)) > 0) "
                                    "order by updated_at desc limit 100", find)
        else:
            # one not yet delivered stays listed however long it has been still: this list is the only way to edit or stop it
            rows = await conn.fetch(_SHOWN + "(status <> 'delivered' or order_id in " + _NEWEST + ") order by updated_at desc")
    out = []
    for r in rows:
        state = json.loads(r["state"])
        sent = bool(state.get("klaviyo_sent"))
        told = state.get("told_number") or (state.get("tracking_number") if sent else None)
        told_email = state.get("told_email")
        needs = _PROBLEMS.get(str(state.get("problem") or "").partition(": ")[0], ("", ""))[0] if r["status"] == "needs_fix" else ""
        out.append({"order_id": r["order_id"], "tracking_number": r["tracking_number"], "status": r["status"], "tracking_status": r["tracking_status"], "note": r["note"],
                    "task_status": r["task_status"], "task_id": state.get("task_id"), "needs": needs or None,
                    "customer_told": sent and told == r["tracking_number"] and (not told_email or not r["email"] or told_email == r["email"]), "told_number": told,
                    "delivered_at": r["delivered_at"] and r["delivered_at"].isoformat(), "updated_at": r["updated_at"].isoformat()})
    return out


async def _stop_promising(app_db, worker_db) -> None:
    """A row too old to be asked about no longer says its news will be tried again."""
    async with worker_db.unscoped() as conn:
        rows = await conn.fetch("select tenant_id, order_id from shipment where removed_at is null and starts_with(note, $1) and created_at <= now() - make_interval(days => $2)",
                                _UNHANDLED + _PROMISE, ASK_DAYS)
    for row in rows:
        async with app_db.tenant(str(row["tenant_id"])) as conn:
            await conn.execute("update shipment set note = left(replace(note, $2, $3), 400) where order_id = $1", row["order_id"], _PROMISE, _LEFT)


async def cancelled(app_db, tenant_id: str, fulfillment_id: str, said: datetime | None) -> None:
    """Shopify cancelled a fulfillment: its parcel is not coming, so nothing more is asked or told about it. An older message sent again does not revive it."""
    async with app_db.tenant(tenant_id) as conn:
        await conn.execute("update shipment set status = 'stopped', note = $2, state = state || jsonb_build_object('cancelled', true), shop_updated_at = coalesce($3, shop_updated_at), "
                           "updated_at = now() where split_part(shop_fulfillment_id, ':', 1) = $1 and removed_at is null and status <> 'delivered' "
                           "and ($3::timestamptz is null or shop_updated_at is null or shop_updated_at <= $3)", fulfillment_id, _CANCELLED, said)


async def dropped(app_db, tenant_id: str, fulfillment_id: str, kept: list[str], said: datetime | None) -> None:
    """A tracking number was taken off a fulfillment: its parcel is not followed or told about any more. `kept` are the ids of the parcels still listed."""
    async with app_db.tenant(tenant_id) as conn:
        await conn.execute("update shipment set status = 'stopped', note = $2, state = state || '{\"cancelled\": true, \"dropped\": true}'::jsonb, "
                           "shop_updated_at = coalesce($3, shop_updated_at), updated_at = now() where split_part(shop_fulfillment_id, ':', 1) = $1 "
                           "and not shop_fulfillment_id = any($4::text[]) and removed_at is null and status <> 'delivered' "
                           "and ($3::timestamptz is null or shop_updated_at is null or shop_updated_at <= $3)", fulfillment_id, _DROPPED, said, kept)


async def ask_again(app_db, worker_db, limit: int = 200) -> int:
    """The clock's turn for parcels with no news: 17TRACK is asked, and a delivery or a failure it holds is handled as its push would have been."""
    await _stop_promising(app_db, worker_db)
    async with worker_db.unscoped() as conn:
        rows = await conn.fetch(
            "select tenant_id, order_id, tracking_number, tracking_status, state ->> 'status_at' as status_at from shipment where status in ('tracking', 'problem') and removed_at is null "
            "and created_at > now() - make_interval(days => $1) and greatest(updated_at, coalesce(asked_at, updated_at)) < now() - make_interval(hours => $2) "
            "order by asked_at nulls first, updated_at limit $3", ASK_DAYS, QUIET_HOURS, limit)
    waiting: dict[str, list[Any]] = {}
    for row in rows:
        waiting.setdefault(str(row["tenant_id"]), []).append(row)
    for tenant_id, parcels in waiting.items():
        async with app_db.tenant(tenant_id) as conn:
            await conn.execute("update shipment set asked_at = now() where order_id = any($1::text[])", [r["order_id"] for r in parcels])
        try:
            client = (await tools.need(worker_db, tenant_id, "track17")).client()
            try:
                found = await outside.run("parcels", client.get_track_info, [r["tracking_number"] for r in parcels])
            finally:
                client.close()
        except Exception:  # noqa: BLE001  one account's refused key must not stop the others; it is asked again after the quiet hours
            log.warning("17TRACK could not be asked", extra={"event": "tracking_ask_failed"})
            continue
        for r in parcels:
            news = found.get(r["tracking_number"]) or {}
            if news.get("gone"):
                async with app_db.tenant(tenant_id) as conn:
                    await conn.execute("update shipment set status = 'failed', note = $3, state = state - 'registered', updated_at = now() "
                                       "where order_id = $1 and tracking_number = $2 and removed_at is null and (lease_until is null or lease_until < now())",
                                       r["order_id"], r["tracking_number"], _GONE)
                continue
            status = news.get("status")
            # the status already held is news again when the carrier dates it later: a second missed delivery whose pushes were all lost
            newer = bool(r["status_at"]) and (news.get("at") or "") > r["status_at"]
            if status not in ("Delivered", *PROBLEM_STATUSES) or (status == r["tracking_status"] and not newer):
                continue
            try:
                await on_tracking(app_db, worker_db, tenant_id, {"event": "TRACKING_UPDATED", "number": r["tracking_number"], "tag": r["order_id"],
                                                                 "status": status, "sub_status": news.get("sub_status"), "at": news.get("at")})
            except Exception:  # noqa: BLE001  said on the row, and asked about again
                log.warning("a tracking status was not handled", extra={"event": "tracking_status_failed"})
    return len(rows)


async def retry_pending(app_db, worker_db, limit: int = 20) -> int:
    """The clock's turn: orders that did not finish. A minute after the first failed try, then twice as long each time, up to an hour."""
    async with worker_db.unscoped() as conn:
        rows = await conn.fetch("select tenant_id, order_id from shipment where status = 'pending' and removed_at is null "
                                "and updated_at < now() - make_interval(mins => least(2 ^ greatest(attempts - 1, 0), $2)::int) "
                                "and (lease_until is null or lease_until < now()) order by updated_at limit $1", limit, LONGEST_WAIT)
    for row in rows:
        try:
            await run(app_db, worker_db, str(row["tenant_id"]), row["order_id"])
        except Busy:
            continue
    return len(rows)
