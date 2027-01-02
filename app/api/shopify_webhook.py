"""Shopify's webhook endpoint: POST /api/webhooks/shopify.

No credential: the `X-Shopify-Hmac-Sha256` header over the raw body is the authentication (app/connectors/shopify_webhooks.py). The webhook is the trigger and the
sync is the writer: an order that arrives marks its connection due and the clock reads Shopify again, so a repeat or an out-of-order delivery can never count a
sale twice. A paid order is also reported to Meta, and what happened is kept beside the delivery.

The answers are Shopify's contract: 200 once the delivery is recorded (a repeat included, or Shopify keeps sending it), 401 when the seal is wrong, 503 when this
server has no secret. Anything that fails before the delivery is recorded answers 500, so Shopify sends it again.

POST /api/webhooks/tick runs whatever is due. A free host sleeps when idle and its loop with it, so an outside timer calls this (deploy/clock-worker).
Its answer names when the next social post is due, so that the timer can come back for it.

CONFIGURATION: SHOPIFY_WEBHOOK_SECRET, the app's client secret. TICK_SECRET, shared with the timer.
"""
from __future__ import annotations

import hmac
import json
import logging
import os
import re
from datetime import datetime, timezone

import asyncpg
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request

from app.api.auth import Principal, requires
from app.automations import shipping, tools
from app.connectors.shopify_webhooks import SHOP_HEADER, TOPIC_HEADER, WEBHOOK_ID_HEADER, WebhookRejected, verify_signature
from app.conversions import meta, resend, sale
from app.inventory import order_store
from app.inventory import store as inventory_store
from app.social import service as social_service
from app.sync.clock import ensure_schedules, mark_due
from app.api.sms import E164, tidy_number
from app.smsgate import service as texting

log = logging.getLogger("hub")

router = APIRouter(prefix="/api/webhooks")
#: Topics after which the stored figures are out of date.
CHANGES_FIGURES = ("orders/create", "orders/paid", "orders/updated", "orders/edited", "orders/cancelled", "orders/delete", "refunds/create")
MAX_BODY = 2_000_000
#: Topics that carry a tracking number: the order is followed through 17TRACK (app/automations/shipping.py).
FOLLOWS_SHIPPING = ("fulfillments/create", "fulfillments/update")
#: Shopify's requests to erase: a customer's data, or a whole shop's two days after the app is uninstalled.
REDACTS = ("customers/redact", "shop/redact")


async def _keep_sale(worker_db, app_db, shop: str, webhook_id: str, order: dict) -> str | None:
    """The sale is written down for every account holding the shop before the delivery is recorded: a server stopped after that would never be sent it again.
    A database that does not answer fails the delivery, so Shopify sends it again. Returns Meta's click cookie value, when there is one."""
    async with worker_db.unscoped() as conn:
        tenant_ids = sorted({str(r["tenant_id"]) for r in await conn.fetch(_NOT_YET_GIVEN, shop, webhook_id)})
    fbc = None
    for tenant_id in tenant_ids:
        try:
            fbc = await sale.record(app_db, tenant_id, order) or fbc
        except (asyncpg.DataError, asyncpg.UndefinedTableError):  # sending it again would not change it, and the sync counts the order either way
            log.exception("sale not stored", extra={"event": "sale_not_stored"})
    return fbc


async def _paid(worker_db, webhook_id: str, order: dict, fbc: str | None) -> None:
    """Report the sale once, however many accounts hold the shop: one order is one sale."""
    try:
        if sale.said_no(order):
            raise meta.ConversionSkipped("the visitor said no to tracking")
        # held before it is sent, so that a failed or cut off report can be sent again by the clock
        await resend.hold(worker_db, webhook_id, order, fbc)
        result, note = "sent", await meta.send_purchase(order, fbc=fbc)
    except meta.ConversionSkipped as exc:
        result, note = "skipped", str(exc)
    except meta.ConversionFailed as exc:
        result, note = "failed", str(exc)
        log.warning("conversion not sent", extra={"event": "conversion_failed"})
    await resend.keep(worker_db, webhook_id, result, note)


#: The accounts holding a shop that have not been given this delivery yet: one sent again does not start a shipment over.
_NOT_YET_GIVEN = ("select c.tenant_id from platform_connection c where c.platform = 'shopify' and lower(c.external_account) = $1 and c.status = 'active' "
                  "and not exists (select 1 from shopify_delivery d where d.connection_id = c.id and d.webhook_id = $2)")


async def _keep_shipment(worker_db, app_db, shop: str, webhook_id: str, fulfillment: dict) -> list[tuple[str, str]]:
    """A fulfillment with a tracking number is written down for every account holding the shop that connected 17TRACK, and a cancelled one is stopped. This is done
    before the delivery is recorded: a server stopped after that would never be sent it again, while a row already written is run by the clock. Returns what to run."""
    async with worker_db.unscoped() as conn:
        tenant_ids = sorted({str(r["tenant_id"]) for r in await conn.fetch(_NOT_YET_GIVEN, shop, webhook_id)})
    parcels = shipping.boxes(fulfillment)
    to_run: list[tuple[str, str]] = []
    for tenant_id in tenant_ids:
        try:
            if str(fulfillment.get("status") or "") == "cancelled":
                await shipping.cancelled(app_db, tenant_id, str(fulfillment.get("id") or ""), shipping.when(fulfillment.get("updated_at")))
            elif (parcels or isinstance(fulfillment.get("tracking_numbers"), list)) and await tools.load(worker_db, tenant_id, "track17"):
                bare = not fulfillment.get("tracking_numbers") and not fulfillment.get("tracking_number")
                if isinstance(fulfillment.get("tracking_numbers"), list) and fulfillment.get("id") and (parcels or bare):
                    await shipping.dropped(app_db, tenant_id, str(fulfillment["id"])[:64], [p["shop_fulfillment_id"] for p in parcels],
                                           shipping.when(fulfillment.get("updated_at")))
                for order in parcels:
                    order_id, changed = await shipping.save(app_db, tenant_id, order)
                    if changed:
                        to_run.append((tenant_id, order_id))
        except (asyncpg.DataError, shipping.Refused, shipping.Stale):  # sending it again would not change it
            log.warning("shipment not followed", extra={"event": "shipment_failed"})
    return to_run


async def _redact(worker_db, app_db, shop: str, topic: str, body: dict) -> bool:
    """Erase the addresses and held sale reports a redact request names, for every account that ever connected the shop: a disconnected store's rows stay and must go
    too. Done before the delivery is recorded, so a server stopped half way is sent it again, and doing it twice changes nothing. False for a shop nobody connected."""
    async with worker_db.unscoped() as conn:
        owners = await conn.fetch("select id, tenant_id from platform_connection where platform = 'shopify' and lower(external_account) = $1", shop)
    # a store removed with its figures has no connection left: what was written down when it was removed says whose it was
    try:
        async with worker_db.unscoped() as conn:
            removed = await conn.fetch("select tenant_id, order_ids from shopify_removed where shop = $1", shop)
    except asyncpg.UndefinedTableError:
        removed = []
    customer = body.get("customer") if isinstance(body.get("customer"), dict) else {}
    email = str(customer.get("email") or "").strip() or None
    listed = body.get("orders_to_redact")
    named = [str(i) for i in listed] if isinstance(listed, list) else []
    whose: list[tuple[str, list[str], bool]] = []  # account, orders, and whether every shop order it holds goes
    for row in owners:
        connection_id, tenant_id = str(row["id"]), str(row["tenant_id"])
        orders, every = named, False
        async with worker_db.unscoped() as conn:
            if topic == "shop/redact":
                orders = [r["shop_id"] for r in await conn.fetch("select distinct shop_id from shopify_delivery where connection_id = $1::uuid and shop_id is not null", connection_id)]
                every = await conn.fetchval("select count(*) from platform_connection where tenant_id = $1 and platform = 'shopify'", row["tenant_id"]) == 1
            await conn.execute("update shopify_delivery set conversion_event = null where connection_id = $1::uuid and conversion_event is not null "
                               "and ($3 or shop_id = any($2::text[]))", connection_id, orders, topic == "shop/redact")
        try:  # the address a person typed on a dispute is the customer's too
            async with app_db.tenant(tenant_id) as conn:
                await conn.execute("update shopify_dispute set facts = facts - 'customer_ip' where connection_id = $1::uuid and facts ? 'customer_ip' "
                                   "and ($2 or regexp_replace(coalesce(order_id, ''), '^.*/', '') = any($3::text[]))", connection_id, topic == "shop/redact", named)
        except asyncpg.UndefinedTableError:
            pass
        whose.append((tenant_id, orders, every))
    for row in removed:
        orders, every = named, False
        if topic == "shop/redact":
            orders = list(row["order_ids"])
            async with worker_db.unscoped() as conn:
                every = await conn.fetchval("select count(*) from platform_connection where tenant_id = $1 and platform = 'shopify'", row["tenant_id"]) == 0
        whose.append((str(row["tenant_id"]), orders, every))
    for tenant_id, orders, every in whose:
        await shipping.forget(app_db, tenant_id, orders, email, every)
        phone = tidy_number(str(customer.get("phone") or ""))
        if topic == "customers/redact" and re.fullmatch(E164, phone):
            try:
                async with app_db.tenant(tenant_id) as conn:
                    await texting.erase(conn, phone)
            except asyncpg.UndefinedTableError:  # a database without texting holds no texts
                pass
    if topic == "shop/redact":
        for row in removed:  # the note of a removed shop is about the shop too, and goes once it has been used
            async with app_db.tenant(str(row["tenant_id"])) as conn:
                await conn.execute("delete from shopify_removed where shop = $1", shop)
    return bool(owners or removed)


async def _shipped(worker_db, app_db, shipments: list[tuple[str, str]]) -> None:
    for tenant_id, order_id in shipments:
        try:
            await shipping.run(app_db, worker_db, tenant_id, order_id)
        except Exception:  # noqa: BLE001  the row is kept and the clock runs it again
            log.warning("shipment not followed", extra={"event": "shipment_failed"})


def _sent_at(header: str) -> datetime | None:
    """When the event happened, as Shopify stamps it; None when there is no readable stamp."""
    try:
        at = datetime.fromisoformat(header.replace("Z", "+00:00")[:32])
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


async def _name_of(conn, connection_id: str, number: str) -> str | None:
    """What an earlier delivery called the order Shopify numbers `number`. None on a database without migration 071."""
    try:
        async with conn.transaction():
            return await conn.fetchval("select order_id from shopify_delivery where connection_id = $1::uuid and shop_id = $2 and order_id <> shop_id "
                                       "order by received_at desc limit 1", connection_id, number)
    except asyncpg.UndefinedColumnError:
        return None


async def _keep_number(conn, connection_id: str, webhook_id: str, number: str | None) -> None:
    try:
        async with conn.transaction():
            await conn.execute("update shopify_delivery set shop_id = $3 where connection_id = $1::uuid and webhook_id = $2", connection_id, webhook_id, number)
    except asyncpg.UndefinedColumnError:
        pass


@router.post("/shopify")
async def shopify_webhook(request: Request, background: BackgroundTasks):
    secret = os.environ.get("SHOPIFY_WEBHOOK_SECRET", "")
    if not secret:
        raise HTTPException(status_code=503, detail="the Shopify webhook is not configured here")
    raw = await request.body()
    if len(raw) > MAX_BODY:
        raise HTTPException(status_code=413, detail="too large")
    try:
        verify_signature(raw, request.headers, secret)
    except WebhookRejected as exc:
        log.warning("webhook rejected: %s", exc, extra={"event": "webhook_rejected"})
        raise HTTPException(status_code=401, detail="not authentic") from None
    webhook_id = request.headers.get(WEBHOOK_ID_HEADER, "")
    shop = request.headers.get(SHOP_HEADER, "").lower()
    topic = request.headers.get(TOPIC_HEADER, "")
    try:
        body = json.loads(raw)
    except ValueError:
        body = None
    if not webhook_id or not shop or not topic or not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="not a Shopify delivery")
    order_id = body.get("order_id") if topic.startswith(("refunds/", "fulfillments/")) else body.get("id") if topic.startswith("orders/") else None

    # what the shop's admin calls the order (#1088), where the message says; a shipment's name carries its own number after a dot
    named = str(body.get("name") or "").split(".")[0] if topic.startswith(("orders/", "fulfillments/")) else ""
    called = named[:40] or (None if order_id is None else str(order_id))

    number = None if order_id is None else str(order_id)
    db = request.app.state.worker_db
    fresh: list[str] = []
    owners: list[str] = []
    gone: list[tuple[str, str]] = []
    to_run = await _keep_shipment(db, request.app.state.db, shop, webhook_id, body) if topic in FOLLOWS_SHIPPING else []
    erased = topic in REDACTS and await _redact(db, request.app.state.db, shop, topic, body)
    fbc = await _keep_sale(db, request.app.state.db, shop, webhook_id, body) if topic == "orders/paid" else None
    async with db.unscoped() as conn:
        connections = await conn.fetch(
            "select id, tenant_id from platform_connection where platform = 'shopify' and lower(external_account) = $1 and status = 'active'", shop,
        )
        if topic in CHANGES_FIGURES:
            await ensure_schedules(conn)
        for row in connections:
            connection_id = str(row["id"])
            kept = called
            if topic.startswith("refunds/") and number is not None:
                # a refund carries no name: an earlier message about the same order did
                kept = await _name_of(conn, connection_id, number) or called
            added = await conn.fetchval(
                "insert into shopify_delivery (connection_id, webhook_id, tenant_id, topic, order_id) values ($1::uuid, $2, $3, $4, $5) "
                "on conflict (connection_id, webhook_id) do nothing returning 1",
                connection_id, webhook_id, row["tenant_id"], topic, kept,
            )
            if not added:
                continue
            await _keep_number(conn, connection_id, webhook_id, number)
            fresh.append(connection_id)
            owners.append(str(row["tenant_id"]))
            if topic in CHANGES_FIGURES:
                await mark_due(conn, connection_id)
            if topic == "app/uninstalled":
                # Shopify sends a delivery again for hours. A store read well since this uninstall has been connected again, and stays connected.
                revoked = await conn.fetchval(
                    "update platform_connection set status = 'revoked' where id = $1::uuid and not exists "
                    "(select 1 from sync_run r where r.connection_id = $1::uuid and r.status in ('succeeded', 'partial') and r.started_at > $2::timestamptz) returning 1",
                    connection_id, _sent_at(request.headers.get("x-shopify-triggered-at", "")))
                if revoked:
                    gone.append((str(row["tenant_id"]), connection_id))

    if erased and not connections:
        return {"result": "received"}  # a disconnected store: there is no delivery to record it on, and its data is erased
    if not connections:
        # 200: an unknown shop will not become known by being sent again, and repeated failures make Shopify drop the subscription
        log.warning("webhook for a shop with no connection", extra={"event": "webhook_unknown_shop"})
        return {"result": "no connection for this shop"}
    if not fresh:
        return {"result": "already received"}
    if gone:
        # before the answer, since nothing would do it later: a recorded delivery is not handled twice
        await _gone(request.app.state.db, gone)
    if topic == "orders/paid":
        if not sale.said_no(body):
            # held before the answer, so that a report this server is stopped before sending is sent by the clock
            await resend.hold(db, webhook_id, body, fbc)
        background.add_task(_paid, db, webhook_id, body, fbc)
    if to_run:
        background.add_task(_shipped, db, request.app.state.db, to_run)
    if topic in CHANGES_FIGURES:
        # last: these run one after another, and a long or failed sync must not stand between an order and its sale being kept
        background.add_task(request.app.state.run_due)
    return {"result": "received"}


async def _gone(db, stores: list[tuple[str, str]]) -> None:
    """An uninstalled store leaves the draft orders and the stock plan, as one disconnected on the page does."""
    for tenant_id, connection_id in stores:
        try:
            async with db.tenant(tenant_id) as conn:
                if await conn.fetchval("select to_regclass('inventory_plan_run') is null"):
                    continue
                await order_store.drop_draft_lines(conn, connection_id, "the shop uninstalled the app")
            async with db.tenant(tenant_id) as conn:
                await inventory_store.recalculate(conn, tenant_id, datetime.now(timezone.utc).date())
        except LookupError:
            pass
        except Exception:  # noqa: BLE001 - the store is already revoked; the next Recalculate works the plan out
            log.exception("uninstall clean up failed", extra={"event": "uninstall_cleanup_failed", "tenant_id": tenant_id})


@router.get("/deliveries")
async def deliveries(request: Request, principal: Principal = Depends(requires("read:runs"))):
    """What the stores sent lately and what became of each sale report: without it a lost or refused report cannot be seen."""
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        # the newest, and the reports that failed even when newer messages have pushed them past those
        found = await conn.fetch("with newest as (select connection_id, webhook_id from shopify_delivery order by received_at desc limit 50), "
                                 "failed as (select connection_id, webhook_id from shopify_delivery where conversion = 'failed' order by received_at desc limit 50) "
                                 "select d.received_at, d.topic, d.order_id, d.conversion, d.conversion_note, c.external_account as store "
                                 "from shopify_delivery d join platform_connection c on c.id = d.connection_id "
                                 "where (d.connection_id, d.webhook_id) in (select * from newest union select * from failed) order by d.received_at desc")
    return {"deliveries": [{**dict(r), "received_at": r["received_at"].isoformat()} for r in found]}


@router.post("/tick", status_code=202)
async def tick(request: Request, background: BackgroundTasks):
    secret = os.environ.get("TICK_SECRET", "")
    if not secret:
        raise HTTPException(status_code=503, detail="no timer is set up here")
    if not hmac.compare_digest(request.headers.get("authorization", "").encode(), f"Bearer {secret}".encode()):
        raise HTTPException(status_code=401, detail="not authentic")
    background.add_task(request.app.state.run_due)
    try:
        due = await social_service.next_due(request.app.state.worker_db)
    except Exception:  # noqa: BLE001  the run has been asked for whatever this says, and the timer still has its own
        log.exception("next post time not read", extra={"event": "next_due_failed"})
        due = None
    return {"accepted": True, "next_due": due.isoformat() if due else None}
