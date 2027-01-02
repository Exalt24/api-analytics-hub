"""Purchase order tracking and the plan workbook as HTTP calls: list, make, move, receive and read orders, run the late check, and download the workbook of the stored plan.

WHO MAY DO WHAT, by the key's role (app/api/auth.py): every role reads (`read:inventory`); an operator or admin changes anything (`write:inventory`). The tenant comes from the key and nowhere
else. An order id that belongs to another tenant answers 404 with exactly the body of an id that does not exist, because row level security shows the other tenant's order to no one.

STATUSES. 200 done. 201 an order made. 401 and 403 as everywhere. 404 no such order, line, supplier or stored plan. 409 a refusal of the rules: an illegal status move, a receipt on an
order that is not open, more received than ordered without `allow_over`, nothing to order or a draft already open. 422 a body that cannot be stored (a quantity of zero, an unknown field).
The refusal text is the order rules' own (app/inventory/orders.py, and the database raises the same codes).
"""
from __future__ import annotations

import re
import uuid
from dataclasses import replace
from datetime import date, datetime, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field

from app import access_rules
from app.api.auth import Principal, requires
from app.connectors import stored
from app.connectors.base import ConnectorError, RateLimited
from app.inventory import alerts, order_store, orders, store, workbook
from app.inventory.reader import ShopifyInventoryReader
from app.inventory.sync import read_store, save_stores

router = APIRouter()

_STATUS_OF: dict[type[orders.OrderError], int] = {
    orders.IllegalMove: 409, orders.NotAllowedInStatus: 409, orders.OverReceipt: 409, orders.AlreadyRecorded: 409, orders.NothingToOrder: 409, orders.ExpectedTooEarly: 422, orders.BadQuantity: 422, orders.NotFound: 404,
}
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def refuse(exc: orders.OrderError) -> HTTPException:
    return HTTPException(status_code=_STATUS_OF.get(type(exc), 400), detail=str(exc))


def _today() -> date:
    return datetime.now(timezone.utc).date()


def _order_id(value: str) -> str:
    """A malformed id is the same 404 as an id nobody has, so the route never feeds the database a string it would answer with a 500."""
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise HTTPException(status_code=404, detail="no such purchase order") from None


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateOrder(Strict):
    supplier: str = Field(min_length=1, max_length=120)


# the dates the pages take; the database would keep the ends of the calendar as "infinity", which nothing can show
Day = Annotated[date, Field(ge=date(2000, 1, 1), le=date(2099, 12, 31))]


class MoveBody(Strict):
    to: str = Field(max_length=30)
    on: Day | None = None
    expected_on: Day | None = None
    note: str | None = Field(default=None, max_length=500)


class ExpectedBody(Strict):
    expected_on: Day


class ReceiptLine(Strict):
    line_id: int
    quantity: int
    #: how many the line showed as received when the caller read it: with it, the same request sent twice is refused the second time
    received: int | None = None


class ReceiptBody(Strict):
    lines: list[ReceiptLine] = Field(min_length=1, max_length=200)
    allow_over: bool = False
    on: Day | None = None


def _who(principal: Principal) -> str:
    return "api key %s" % principal.key_id[:8]


@router.get("/api/inventory/orders")
async def list_orders(request: Request, status_filter: str | None = Query(default=None, alias="status"), principal: Principal = Depends(requires("read:inventory"))):
    """The tenant's orders with their lines. `?status=open` lists the placed and unfinished ones; any status name lists that one."""
    wanted = list(orders.OPEN_STATUSES) if status_filter == "open" else [status_filter] if status_filter else None
    if wanted and any(s not in orders.STATUSES for s in wanted):
        raise HTTPException(status_code=422, detail="status must be open or one of %s" % ", ".join(orders.STATUSES))
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        return {"as_of": _today(), "orders": await order_store.list_orders(conn, statuses=wanted, as_of=_today())}


@router.post("/api/inventory/orders", status_code=status.HTTP_201_CREATED)
async def create_order(body: CreateOrder, request: Request, principal: Principal = Depends(requires("write:inventory"))):
    """A draft order for one supplier from the latest stored plan: the lines, quantities and costs are the plan's."""
    try:
        async with request.app.state.db.tenant(principal.tenant_id) as conn:
            oid = await order_store.create_from_plan(conn, body.supplier, _who(principal))
            return await order_store.get_order(conn, oid, as_of=_today())
    except orders.OrderError as exc:
        raise refuse(exc) from None


@router.get("/api/inventory/orders/{order_id}")
async def get_order(order_id: str, request: Request, principal: Principal = Depends(requires("read:inventory"))):
    try:
        async with request.app.state.db.tenant(principal.tenant_id) as conn:
            return await order_store.get_order(conn, _order_id(order_id), as_of=_today())
    except orders.OrderError as exc:
        raise refuse(exc) from None


@router.post("/api/inventory/orders/{order_id}/status")
async def move_order(order_id: str, body: MoveBody, request: Request, principal: Principal = Depends(requires("write:inventory"))):
    """Move an order to another status. Placing it (`ordered`) sets the expected date from the supplier's lead time unless `expected_on` is given."""
    try:
        async with request.app.state.db.tenant(principal.tenant_id) as conn:
            oid = _order_id(order_id)
            counted = body.to == "cancelled" and await order_store.plan_counts(conn, oid)
            await order_store.move(conn, oid, body.to, _who(principal), on=body.on, expected_on=body.expected_on, note=body.note)
            if counted:
                await store.recalculate(conn, principal.tenant_id, _today())    # the stored plan must not go on counting goods that are not coming
            return await order_store.get_order(conn, order_id, as_of=_today())
    except orders.OrderError as exc:
        raise refuse(exc) from None


@router.post("/api/inventory/orders/{order_id}/expected")
async def set_expected(order_id: str, body: ExpectedBody, request: Request, principal: Principal = Depends(requires("write:inventory"))):
    try:
        async with request.app.state.db.tenant(principal.tenant_id) as conn:
            await order_store.set_expected(conn, _order_id(order_id), body.expected_on, _who(principal))
            return await order_store.get_order(conn, order_id, as_of=_today())
    except orders.OrderError as exc:
        raise refuse(exc) from None


@router.post("/api/inventory/orders/{order_id}/receipts")
async def receive(order_id: str, body: ReceiptBody, request: Request, principal: Principal = Depends(requires("write:inventory"))):
    """Record units received on one or more lines, all or none. More than ordered is refused (409) unless `allow_over` is true, and then the line is flagged."""
    try:
        async with request.app.state.db.tenant(principal.tenant_id) as conn:
            await order_store.receive(conn, _order_id(order_id), [(l.line_id, l.quantity) for l in body.lines], _who(principal), allow_over=body.allow_over, on=body.on,
                                      seen={l.line_id: l.received for l in body.lines if l.received is not None})
            return await order_store.get_order(conn, order_id, as_of=_today())
    except orders.OrderError as exc:
        raise refuse(exc) from None


@router.post("/api/inventory/plan")
async def recalculate_plan(request: Request, principal: Principal = Depends(requires("write:inventory"))):
    """Work the plan out again from what is stored now. It replaces the plan of the same day."""
    try:
        async with request.app.state.db.tenant(principal.tenant_id) as conn:
            as_of, variants = await store.recalculate(conn, principal.tenant_id, _today())
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    return {"as_of": as_of, "variants": variants}


NO_STORE_FOR_STOCK = "No Shopify store is connected to this account, so there is no stock to read. Connect one on the Access page."


async def _plan(conn, tenant_id: str) -> tuple[date, int]:
    """The plan worked out again, or for the first time."""
    try:
        return await store.recalculate(conn, tenant_id, _today())
    except LookupError:
        _, rows = await store.make_plan(conn, tenant_id, _today())
        return _today(), len(rows)


@router.post("/api/inventory/stock")
async def read_stock(request: Request, principal: Principal = Depends(requires("write:inventory"))):
    """Read the stock and recent orders of every connected store, store them, and work the plan out. A store that cannot be read is named and keeps what it had."""
    db = request.app.state.db
    async with db.tenant(principal.tenant_id) as conn:
        shops = await conn.fetch("select id, external_account from platform_connection where platform = 'shopify' and status = 'active' order by created_at, id")
        held = {r["id"]: r["currency"] for r in await conn.fetch("select connection_id::text as id, max(currency) as currency from inventory_order_line group by connection_id")}
        first_read = bool(shops) and await conn.fetchval("select exists (select 1 from inventory_variant where connection_id = $1)", shops[0]["id"])
    if not shops:
        raise HTTPException(status_code=409, detail=NO_STORE_FOR_STOCK)
    reads, names, not_read, refused = [], [], [], None
    took_over = False
    # The plan is in the currency of the sales it already holds, so a store in another one stays out whichever answers this time. The store those sales are from may change it.
    anchor = next((str(s["id"]) for s in shops if str(s["id"]) in held), None)
    currency = held.get(anchor) if anchor else held.get(None)
    for shop in shops:
        name = shop["external_account"]
        try:
            connector = await stored.stored_connector(request.app.state.worker_db, principal.tenant_id, str(shop["id"]))
        except stored.Unreadable as exc:
            refused = refused or HTTPException(status_code=409, detail=str(exc))
            not_read.append("%s was not read: %s." % (name, str(exc).rstrip(".")))
            continue
        try:
            read = await read_store(str(shop["id"]), ShopifyInventoryReader(connector), today=_today())
        except ConnectorError as exc:
            said = str(exc).rstrip(".")
            # what a busy or unreachable store leaves behind is class names and status codes, which are not for a page
            if isinstance(exc, RateLimited):
                said = "the store did not answer" if re.search(r"transport|\b5\d\d\b", said) else "the store asked us to slow down"
            why = "The stock of %s could not be read: %s." % (name, said)
            if exc.code in ("auth_expired", "auth_revoked", "protected_data_denied"):
                why += " The store's token needs to read products, inventory and orders."
            elif exc.retryable:
                why += " Try again in a few minutes."
            refused = refused or HTTPException(status_code=424, detail=why)
            not_read.append(why)
            continue
        except (ValueError, LookupError) as exc:
            refused = refused or HTTPException(status_code=422, detail=str(exc))
            not_read.append("%s was not read: %s." % (name, str(exc).rstrip(".")))
            continue
        finally:
            await connector.aclose()
        sells_in = {line.currency for line in read.lines}
        # the first connected store was never read, so the plan took another store's currency while it could not be reached: it is the first one's again
        if shop["id"] == shops[0]["id"] and not first_read and currency and sells_in and currency not in sells_in:
            took_over, anchor, currency = True, None, next(iter(sorted(sells_in)))
        elif str(shop["id"]) == anchor and sells_in:
            currency = next(iter(sorted(sells_in)))
        elif currency and sells_in and sells_in != {currency}:
            not_read.append("%s was not read: it sells in %s and the plan is in %s." % (name, ", ".join(sorted(sells_in)), currency))
            continue
        currency = currency or next(iter(sorted(sells_in)), None)
        reads.append(read)
        names.append(name)
    if not reads:
        # with more than one store to put right, every one is named now rather than one per press
        if refused and len(not_read) == 1:
            raise refused
        raise HTTPException(status_code=refused.status_code if refused else 422, detail=" ".join(not_read))
    try:
        kept = await save_stores(db, principal.tenant_id, reads, today=_today(), unowned=reads[0].connection_id == str(shops[0]["id"]))
    except (ValueError, LookupError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    if not kept:
        gone = "The store was disconnected while it was being read, so nothing was stored."
        if len(shops) > 1:
            gone = " ".join(["%s %s being read, so nothing was stored." % (" and ".join(names), "was disconnected while it was" if len(names) == 1 else "were disconnected while they were"),
                             *not_read])
        raise HTTPException(status_code=409, detail=gone)
    not_read += ["%s was disconnected while it was being read." % name for read, name in zip(reads, names) if read.connection_id not in kept]
    names = [name for read, name in zip(reads, names) if read.connection_id in kept]
    reads = [read for read in reads if read.connection_id in kept]
    async with db.tenant(principal.tenant_id) as conn:
        first = str(shops[0]["id"])
        # the plan is in the first store's money: a connected store that got in while it could not be read, in another, leaves again
        if first in kept and (took_over or anchor == first):
            connected = {str(shop["id"]) for shop in shops} - {first}
            await store.set_aside(conn, [cid for cid, sold_in in held.items() if cid in connected and sold_in and sold_in != currency])
        as_of, _ = await _plan(conn, principal.tenant_id)
    # what the stores returned just now, not how many rows the plan has
    return {"as_of": as_of, "variants": sum(len(read.variants) for read in reads), "store": " and ".join(names), "not_read": not_read}


@router.get("/api/inventory/suppliers")
async def suppliers(request: Request, principal: Principal = Depends(requires("read:inventory"))):
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        return await store.setup(conn)


class SupplierBody(Strict):
    name: str = Field(min_length=1, max_length=120)
    lead_time_days: int = Field(ge=0, le=365)
    products: list[uuid.UUID] = Field(default_factory=list, max_length=2000)
    moq: int | None = Field(default=None, ge=1, le=1_000_000)
    pack_size: int | None = Field(default=None, ge=1, le=1_000_000)
    unit_cost_minor: int | None = Field(default=None, ge=0, le=10**12)
    currency: str | None = Field(default=None, pattern="^[A-Z]{3}$")
    #: the lead time the form was filled with by "Change": one raised on another screen since then is not put back
    seen_lead_time_days: int | None = Field(default=None, ge=0, le=365)
    #: the products the form showed on this supplier: one moved or taken off since, and still ticked, is not quietly put back
    seen_products: list[uuid.UUID] = Field(default_factory=list, max_length=2000)
    #: what a person took away from the supplier's record as the form showed it: products unticked, and figures whose box was emptied
    remove_products: list[uuid.UUID] = Field(default_factory=list, max_length=2000)
    clear: list[Literal["moq", "pack_size", "unit_cost"]] = Field(default_factory=list, max_length=3)


@router.post("/api/inventory/suppliers")
async def save_supplier(body: SupplierBody, request: Request, principal: Principal = Depends(requires("write:inventory"))):
    """Add a supplier or change its lead time, name it for the chosen products, and work the plan out again."""
    name = " ".join(body.name.split())
    if not name:
        raise HTTPException(status_code=422, detail="Give the supplier a name.")
    if (body.unit_cost_minor is None) != (body.currency is None):
        raise HTTPException(status_code=422, detail="Give the unit cost and its currency together.")
    if not body.products and any(figure is not None for figure in (body.moq, body.pack_size, body.unit_cost_minor)):
        raise HTTPException(status_code=422, detail="Choose the products the minimum order, pack size and cost are for.")
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        name = await store.supplier_named(conn, name) or name
        if body.seen_lead_time_days is not None:
            held = await conn.fetchval("select lead_time_days from inventory_supplier where name = $1 for update", name)
            if held is not None and held not in (body.seen_lead_time_days, body.lead_time_days):
                raise HTTPException(status_code=409, detail=f"The lead time for {name} was changed since this form was filled, to {held} days, "
                                    "so nothing was saved. Press Change to see it.")
        back = set(body.products) & set(body.seen_products)
        if back:
            moved = await conn.fetchrow(
                "select v.product_title, v.variant_title, s.name as now from inventory_variant v left join inventory_supplier s on s.id = v.supplier_id "
                "where v.id = any($1::uuid[]) and lower(coalesce(s.name, '')) <> lower($2) order by v.product_title, v.variant_title limit 1 for update of v",
                [str(p) for p in back], name)
            if moved is not None:
                product = " ".join(filter(None, (moved["product_title"], moved["variant_title"])))
                what = "moved to %s" % moved["now"] if moved["now"] else "taken off %s" % name
                raise HTTPException(status_code=409, detail=f"{product} was {what} since this form was filled, so nothing was saved. Press Change to see it.")
        supplier_id = await store.upsert_supplier(conn, principal.tenant_id, name=name, lead_time_days=body.lead_time_days)
        named = await store.assign_many(conn, supplier_id, [str(p) for p in body.products], moq=body.moq, pack_size=body.pack_size,
                                        unit_cost_minor=body.unit_cost_minor, currency=body.currency) if body.products else 0
        if body.remove_products:
            await store.unassign(conn, supplier_id, [str(p) for p in body.remove_products])
        if body.clear and body.products:
            await store.clear_figures(conn, supplier_id, [str(p) for p in body.products], body.clear)
        if await conn.fetchval("select exists (select 1 from inventory_variant)"):
            await _plan(conn, principal.tenant_id)
    return {"name": name, "lead_time_days": body.lead_time_days, "products": named}


class ClearBody(Strict):
    products: list[uuid.UUID] = Field(min_length=1, max_length=2000)


@router.post("/api/inventory/suppliers/clear")
async def clear_supplier(body: ClearBody, request: Request, principal: Principal = Depends(requires("write:inventory"))):
    """Take products off their supplier, for one named by mistake, and work the plan out again."""
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        cleared = await store.clear_suppliers(conn, [str(p) for p in body.products])
        if cleared:
            await _plan(conn, principal.tenant_id)
    return {"products": cleared}


class SupplierName(Strict):
    name: str = Field(min_length=1, max_length=120)


@router.post("/api/inventory/suppliers/remove")
async def remove_supplier(body: SupplierName, request: Request, principal: Principal = Depends(requires("write:inventory"))):
    """Remove a supplier, one typed wrongly for instance. Its products stay, without a supplier."""
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        name = await store.supplier_named(conn, " ".join(body.name.split()))
        if name is None:
            raise HTTPException(status_code=404, detail="There is no supplier by that name.")
        if await store.supplier_has_open_order(conn, name):
            raise HTTPException(status_code=409, detail="%s has an order that is not received or cancelled. Finish or cancel it first." % name)
        products = await store.remove_supplier(conn, name)
        if await conn.fetchval("select exists (select 1 from inventory_variant)"):
            await _plan(conn, principal.tenant_id)
    return {"name": name, "products": products}


@router.post("/api/inventory/late-check")
async def late_check(request: Request, principal: Principal = Depends(requires("write:inventory"))):
    """Raise the late alert for each open order past its expected date, once each. Safe to call as often as a scheduler likes: an order already reported is counted, not raised again."""
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        raised = await order_store.raise_late_alerts(conn, principal.tenant_id, _today())
    return {"as_of": _today(), "raised": raised.new, "already_raised": raised.already_raised, "kind": alerts.LATE_KIND}


@router.get("/api/inventory/workbook")
async def plan_workbook(request: Request, as_of: date | None = None, service_level: float | None = Query(default=None, ge=0.5, lt=1), review_days: int | None = Query(default=None, ge=0, le=365),
                        promo_factor: float | None = Query(default=None, gt=0, le=20), promo_from: date | None = None, promo_to: date | None = None,
                        principal: Principal = Depends(requires("read:inventory"))):
    """The stored plan as an Excel workbook with live formulas. The promotion cells default to the largest promotion entered for all variants; pass `promo_factor`, `promo_from` and
    `promo_to` to start from another."""
    access_rules.require(principal, access_rules.DOWNLOAD_FILE)
    try:
        async with request.app.state.db.tenant(principal.tenant_id) as conn:
            data = await store.workbook_inputs(conn, as_of, service_level=service_level, review_days=review_days, promo_factor=promo_factor, promo_from=promo_from, promo_to=promo_to)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    if access_rules.first_day(principal):
        data = replace(data, revenue_hidden=True)
    try:
        content = workbook.build_workbook(data)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    return Response(content=content, media_type=XLSX, headers={"Content-Disposition": 'attachment; filename="%s"' % workbook.filename(data.as_of)})
