"""Database side of inventory planning: variants, dated snapshots, order lines, suppliers, promotions and the stored plan.

Every function takes an asyncpg connection from `Database.tenant(...)`, so row level security scopes it and nothing here writes `WHERE tenant_id = ...` for isolation (the tenant id is
passed only to fill the column on an insert, and the policy's WITH CHECK refuses a row for any other tenant). The tables are migrations/020_inventory_planning.sql.
"""
from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import fields
from datetime import date, timedelta
from typing import Sequence

import asyncpg

from . import alerts, model, orders, workbook
from .model import PlanParams, PlanRow, Promo, VariantInput
from .reader import OrderLine, VariantStock


# ------------------------------------------------------------------------------------------------------- suppliers and variants

async def upsert_supplier(conn: asyncpg.Connection, tenant_id: str, *, name: str, lead_time_days: int, lead_time_sd_days: float | None = None, note: str | None = None) -> str:
    """Add a supplier or change it. The spread of its lead time and its note are kept when they are not given: the page that names products asks for neither."""
    row = await conn.fetchrow(
        """insert into inventory_supplier (tenant_id, name, lead_time_days, lead_time_sd_days, note) values ($1::uuid, $2, $3, coalesce($4::double precision, 0), $5)
           on conflict (tenant_id, name) do update set lead_time_days = excluded.lead_time_days, lead_time_sd_days = coalesce($4::double precision, inventory_supplier.lead_time_sd_days),
               note = coalesce($5, inventory_supplier.note)
           returning id""", tenant_id, name, lead_time_days, lead_time_sd_days, note)
    return str(row["id"])


async def find_variant(conn: asyncpg.Connection, ref: str) -> asyncpg.Record:
    """A variant by SKU or by its Shopify id (the numeric tail or the whole gid). Several matches or none is an error, never a guess."""
    rows = await conn.fetch(
        "select * from inventory_variant where sku = $1 or variant_gid = $1 or variant_gid = 'gid://shopify/ProductVariant/' || $1", ref)
    if not rows:
        raise LookupError("no variant matches %r" % ref)
    if len(rows) > 1:
        raise LookupError("%d variants match %r, name one by its Shopify id" % (len(rows), ref))
    return rows[0]


async def assign_supplier(conn: asyncpg.Connection, ref: str, supplier: str | None, *, moq: int | None = None, pack_size: int | None = None,
                          unit_cost_minor: int | None = None, currency: str | None = None) -> str:
    """Name the supplier of a variant (None clears it) and, when given, its minimum order quantity, pack size and unit cost. Returns the variant id."""
    variant = await find_variant(conn, ref)
    supplier_id = None
    if supplier is not None:
        supplier_id = await conn.fetchval("select id from inventory_supplier where name = $1", supplier)
        if supplier_id is None:
            raise LookupError("no supplier named %r" % supplier)
    await conn.execute(
        """update inventory_variant set supplier_id = $2::uuid, moq = coalesce($3, moq), pack_size = coalesce($4, pack_size),
               unit_cost_minor = coalesce($5, unit_cost_minor), currency = coalesce($6, currency), updated_at = now() where id = $1::uuid""",
        variant["id"], supplier_id, moq, pack_size, unit_cost_minor, currency)
    return str(variant["id"])


async def live_variants(conn: asyncpg.Connection) -> list[dict]:
    """The products the plan and the supplier form are about, with their supplier: not those the shop has deleted and not those of a store that was disconnected.
    With more than one store connected each product says which store's it is, since the same product sells in both."""
    several = await conn.fetchval("select count(*) > 1 from platform_connection where platform = 'shopify' and status <> 'revoked'")
    rows = await conn.fetch(
        """select v.*, s.name as supplier_name, s.lead_time_days, s.lead_time_sd_days, c.external_account as store_account
             from inventory_variant v left join inventory_supplier s on s.id = v.supplier_id left join platform_connection c on c.id = v.connection_id
            where v.gone_at is null and c.status is distinct from 'revoked' order by v.product_title, v.variant_title, c.external_account, v.id""")
    found = [dict(r) for r in rows]
    if several:
        for v in found:
            if v["store_account"]:
                v["product_title"] = "%s (%s)" % (v["product_title"], v["store_account"].removesuffix(".myshopify.com"))
    return found


async def supplier_named(conn: asyncpg.Connection, name: str) -> str | None:
    """The supplier already entered under this name in any letter case, as it was written."""
    return await conn.fetchval("select name from inventory_supplier where lower(name) = lower($1) order by (name = $1) desc, name limit 1", name)


async def clear_suppliers(conn: asyncpg.Connection, variant_ids: Sequence[str]) -> int:
    """Take these products off their supplier. Their cost, minimum order and pack size stay."""
    done = await conn.fetch("update inventory_variant set supplier_id = null, updated_at = now() where id = any($1::uuid[]) and supplier_id is not null returning id", list(variant_ids))
    return len(done)


async def unassign(conn: asyncpg.Connection, supplier_id: str, variant_ids: Sequence[str]) -> None:
    """Take these products off this supplier, and only this one."""
    await conn.execute("update inventory_variant set supplier_id = null, updated_at = now() where supplier_id = $1::uuid and id = any($2::uuid[])", supplier_id, list(variant_ids))


async def clear_figures(conn: asyncpg.Connection, supplier_id: str, variant_ids: Sequence[str], figures: Sequence[str]) -> None:
    """Forget the named figures (moq, pack_size, unit_cost) of these products of this supplier. No minimum and no pack are both 1."""
    await conn.execute(
        """update inventory_variant set moq = case when $3 then 1 else moq end, pack_size = case when $4 then 1 else pack_size end,
               unit_cost_minor = case when $5 then null else unit_cost_minor end, currency = case when $5 then null else currency end, updated_at = now()
            where supplier_id = $1::uuid and id = any($2::uuid[])""",
        supplier_id, list(variant_ids), "moq" in figures, "pack_size" in figures, "unit_cost" in figures)


async def supplier_has_open_order(conn: asyncpg.Connection, name: str) -> bool:
    return await conn.fetchval("select exists (select 1 from inventory_purchase_order o join inventory_supplier s on s.id = o.supplier_id "
                               "where s.name = $1 and o.status not in ('received', 'cancelled'))", name)


async def remove_supplier(conn: asyncpg.Connection, name: str) -> int:
    """Delete the supplier. How many products it leaves without one."""
    products = await conn.fetchval("select count(*) from inventory_variant v join inventory_supplier s on s.id = v.supplier_id where s.name = $1 and v.gone_at is null", name)
    await conn.execute("delete from inventory_supplier where name = $1", name)
    return products


async def setup(conn: asyncpg.Connection) -> dict:
    """The suppliers and the products they can be named for, as the screen that sets them up shows them."""
    suppliers = await conn.fetch("select name, lead_time_days from inventory_supplier order by name")
    shown = ("product_title", "variant_title", "sku", "moq", "pack_size", "unit_cost_minor", "currency")
    products = [{"id": str(v["id"]), "supplier": v["supplier_name"], **{k: v[k] for k in shown}} for v in await live_variants(conn)]
    return {"suppliers": [dict(r) for r in suppliers], "products": products}


async def assign_many(conn: asyncpg.Connection, supplier_id: str, variant_ids: Sequence[str], *, moq: int | None, pack_size: int | None,
                      unit_cost_minor: int | None, currency: str | None) -> int:
    """Name one supplier for several products. A figure left out keeps what the product already had."""
    done = await conn.fetch(
        """update inventory_variant set supplier_id = $1::uuid, moq = coalesce($3, moq), pack_size = coalesce($4, pack_size),
               unit_cost_minor = coalesce($5, unit_cost_minor), currency = coalesce($6, currency), updated_at = now() where id = any($2::uuid[]) returning id""",
        supplier_id, list(variant_ids), moq, pack_size, unit_cost_minor, currency)
    return len(done)


async def upsert_variants(conn: asyncpg.Connection, tenant_id: str, variants: Sequence[VariantStock], connection_id: str | None = None) -> dict[str, str]:
    """Add or refresh the variants the shop reports. The supplier, minimum order quantity and pack size a person set are never overwritten; a cost the shop reports replaces ours,
    one it does not report leaves ours. Returns variant gid -> variant id."""
    ids: dict[str, str] = {}
    for v in variants:
        row = await conn.fetchrow(
            """insert into inventory_variant (tenant_id, variant_gid, inventory_item_gid, product_gid, product_title, variant_title, sku, tracked, unit_cost_minor, currency, connection_id, listed_on)
               values ($1::uuid, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11::uuid, $12)
               on conflict (tenant_id, variant_gid) do update set inventory_item_gid = excluded.inventory_item_gid, product_gid = excluded.product_gid,
                   product_title = excluded.product_title, variant_title = excluded.variant_title, sku = excluded.sku, tracked = excluded.tracked,
                   unit_cost_minor = coalesce(excluded.unit_cost_minor, inventory_variant.unit_cost_minor),
                   currency = case when excluded.unit_cost_minor is null then inventory_variant.currency else excluded.currency end,
                   connection_id = coalesce(excluded.connection_id, inventory_variant.connection_id), listed_on = coalesce(excluded.listed_on, inventory_variant.listed_on), gone_at = null, updated_at = now()
               returning id""",
            tenant_id, v.variant_gid, v.inventory_item_gid, v.product_gid, v.product_title, v.variant_title, v.sku, v.tracked, v.unit_cost_minor, v.currency, connection_id, v.listed_on)
        ids[v.variant_gid] = str(row["id"])
    return ids


async def set_aside(conn: asyncpg.Connection, connection_ids: Sequence[str]) -> None:
    """Take these stores' products and sales out of the plan, keeping their history: they sell in another currency than the first store. Reading one again brings it back."""
    await conn.execute("delete from inventory_order_line where connection_id = any($1::uuid[])", list(connection_ids))
    await conn.execute("update inventory_variant set gone_at = now() where connection_id = any($1::uuid[])", list(connection_ids))


async def relink_order_lines(conn: asyncpg.Connection) -> int:
    """Give an order line that lost its product (deleted in the shop and added again, or its store removed with its figures and connected again) the product that
    answers now, found by SKU, or by name when it has none.

    Only when exactly one product answers and the order has no other line for it. Without this the goods already on order are offered for ordering a second time."""
    if not await conn.fetchval("select to_regclass('inventory_purchase_order_line') is not null"):
        return 0
    lost = await conn.fetch(
        """select l.id, l.order_id, l.sku, l.description, coalesce(to_jsonb(l) ->> 'store_account', c.external_account) as store_account
             from inventory_purchase_order_line l join inventory_purchase_order o on o.id = l.order_id
             left join inventory_variant g on g.id = l.variant_id left join platform_connection c on c.id = g.connection_id
            where (l.variant_id is null or to_jsonb(g) ->> 'gone_at' is not null) and o.status = any($1::text[]) order by l.id""", ["draft", *orders.OPEN_STATUSES])
    if not lost:
        return 0
    variants = await live_variants(conn)
    found = 0
    for line in lost:
        match = [v for v in variants if line["store_account"] in (None, v["store_account"]) and (v["sku"] == line["sku"] if line["sku"] else line["description"] == (
            v["product_title"] if v["variant_title"] in ("", "Default Title") else "%s - %s" % (v["product_title"], v["variant_title"])))]
        if len(match) == 1:
            done = await conn.execute(
                """update inventory_purchase_order_line set variant_id = $2 where id = $1
                      and not exists (select 1 from inventory_purchase_order_line x where x.order_id = $3 and x.variant_id = $2)""", line["id"], match[0]["id"], line["order_id"])
            found += done.endswith(" 1")
    return found


# ------------------------------------------------------------------------------------------------------- snapshots and order lines

async def save_snapshots(conn: asyncpg.Connection, tenant_id: str, day: date, variants: Sequence[VariantStock], ids: dict[str, str]) -> int:
    """One row per variant for `day`. A second sync the same day corrects that day's row. Returns how many rows were written."""
    for v in variants:
        levels = [{"location": l.location_gid, "name": l.name, "available": l.available, "on_hand": l.on_hand, "committed": l.committed, "incoming": l.incoming} for l in v.levels]
        await conn.execute(
            """insert into inventory_snapshot (tenant_id, variant_id, observed_on, available, on_hand, committed, incoming, levels)
               values ($1::uuid, $2::uuid, $3, $4, $5, $6, $7, $8::jsonb)
               on conflict (variant_id, observed_on) do update set available = excluded.available, on_hand = excluded.on_hand, committed = excluded.committed,
                   incoming = excluded.incoming, levels = excluded.levels, synced_at = now()""",
            tenant_id, ids[v.variant_gid], day, v.available, v.on_hand, v.committed, v.incoming, json.dumps(levels))
    return len(variants)


async def replace_order_lines(conn: asyncpg.Connection, tenant_id: str, window_start: date, window_end: date, lines: Sequence[OrderLine], ids: dict[str, str],
                              stores: dict[str, str] | None = None, read: Sequence[str] = (), unowned: bool = True) -> int:
    """Make the stored lines of [window_start, window_end) exactly the lines read: an order cancelled, edited or removed since the last sync leaves no stale line behind.

    With `read` (the connections that were read) only their lines are replaced, and `unowned` says whether lines that name no store go too. A store that could not be read
    keeps what it had. `stores` gives each line's connection by its line gid."""
    if read:
        await conn.execute("delete from inventory_order_line where processed_on >= $1 and processed_on < $2 and (connection_id = any($3::uuid[]) or ($4 and connection_id is null))",
                           window_start, window_end, list(read), unowned)
    else:
        await conn.execute("delete from inventory_order_line where processed_on >= $1 and processed_on < $2 and connection_id is null", window_start, window_end)
    for ln in lines:
        await conn.execute(
            """insert into inventory_order_line (tenant_id, order_gid, line_gid, variant_id, variant_gid, sku, processed_on, quantity, net_revenue_minor, currency)
               values ($1::uuid, $2, $3, $4::uuid, $5, $6, $7, $8, $9, $10)
               on conflict (tenant_id, line_gid) do update set order_gid = excluded.order_gid, variant_id = excluded.variant_id, variant_gid = excluded.variant_gid,
                   sku = excluded.sku, processed_on = excluded.processed_on, quantity = excluded.quantity, net_revenue_minor = excluded.net_revenue_minor,
                   currency = excluded.currency, synced_at = now()""",
            tenant_id, ln.order_gid, ln.line_gid, ids.get(ln.variant_gid) if ln.variant_gid else None, ln.variant_gid, ln.sku, ln.processed_on, ln.quantity,
            ln.net_revenue_minor, ln.currency)
        if stores and ln.line_gid in stores:
            await conn.execute("update inventory_order_line set connection_id = $2::uuid where line_gid = $1", ln.line_gid, stores[ln.line_gid])
    return len(lines)


# ------------------------------------------------------------------------------------------------------- promotions

async def add_promo(conn: asyncpg.Connection, tenant_id: str, *, ref: str | None, starts_on: date, ends_on: date, factor: float, entered_by: str, note: str | None = None) -> str:
    """A dated promotion factor for one variant (`ref` a SKU or Shopify id) or for every variant (None). The factor is an input a person enters, never a guess."""
    if not entered_by.strip():
        raise ValueError("a promotion is entered by someone")
    variant_id = str((await find_variant(conn, ref))["id"]) if ref else None
    row = await conn.fetchrow(
        """insert into inventory_promo (tenant_id, variant_id, starts_on, ends_on, factor, note, entered_by) values ($1::uuid, $2::uuid, $3, $4, $5, $6, $7) returning id""",
        tenant_id, variant_id, starts_on, ends_on, factor, note, entered_by.strip())
    return str(row["id"])


# ------------------------------------------------------------------------------------------------------- the plan

async def load_inputs(conn: asyncpg.Connection, as_of: date, params: PlanParams) -> tuple[list[VariantInput], dict[str, asyncpg.Record]]:
    """Everything the plan needs for the tenant the connection is scoped to: each variant with its snapshots, daily sales over the two windows, all-time units and revenue,
    supplier lead time and the promotions that apply. Only complete days before `as_of` count, and the snapshot of `as_of` itself is the stock the plan starts from."""
    variants = await live_variants(conn)
    snaps: dict[str, dict[date, int]] = defaultdict(dict)
    latest: dict[str, asyncpg.Record] = {}
    for r in await conn.fetch("select variant_id, observed_on, available, incoming from inventory_snapshot where observed_on <= $1 order by observed_on", as_of):
        key = str(r["variant_id"])
        snaps[key][r["observed_on"]] = r["available"]
        latest[key] = r
    # Goods recorded as received after a variant's stock was last read are on the shelf but not in that reading. Without them a plan worked out again after a delivery
    # would order the same goods a second time. The order tables of 021 may be absent on a database that has only the planning tables.
    arrived: dict[str, int] = {}
    if await conn.fetchval("select to_regclass('inventory_po_event') is not null"):
        arrived = {str(r["variant_id"]): int(r["units"]) for r in await conn.fetch(
            """select l.variant_id, sum((e.detail->>'quantity')::integer)::bigint as units
                 from inventory_po_event e
                 join inventory_purchase_order_line l on l.id = (e.detail->>'line_id')::bigint
                 join lateral (select s.synced_at from inventory_snapshot s where s.variant_id = l.variant_id and s.observed_on <= $1 order by s.observed_on desc limit 1) read on true
                where e.kind = 'receipt' and coalesce((e.detail->>'receipt_at')::timestamptz, e.created_at) > read.synced_at
                group by l.variant_id""", as_of)}
    oldest = min((r["observed_on"] for r in latest.values()), default=as_of)
    window_start = min(oldest, as_of) - timedelta(days=params.recent_days + params.prior_days)
    sales: dict[str, dict[date, int]] = defaultdict(dict)
    for r in await conn.fetch(
            """select variant_id, processed_on, sum(quantity)::bigint as units from inventory_order_line
                where variant_id is not null and processed_on >= $1 and processed_on < $2 group by variant_id, processed_on""", window_start, as_of):
        sales[str(r["variant_id"])][r["processed_on"]] = int(r["units"])
    totals = {str(r["variant_id"]): r for r in await conn.fetch(
        """select variant_id, sum(quantity)::bigint as units, sum(net_revenue_minor)::bigint as revenue, max(currency) as currency from inventory_order_line
            where variant_id is not null and processed_on < $1 group by variant_id""", as_of)}
    promos: dict[str | None, list[Promo]] = defaultdict(list)
    for r in await conn.fetch("select variant_id, starts_on, ends_on, factor from inventory_promo where ends_on >= $1", as_of):
        promos[str(r["variant_id"]) if r["variant_id"] else None].append(Promo(r["starts_on"], r["ends_on"], r["factor"]))

    # What is on order and still to arrive, from the purchase orders a person tracks (migrations/021). A draft, a cancelled order and a received line are not inbound.
    arrivals = orders.arrivals_by_variant([
        (str(r["variant_id"]), r["status"], r["quantity_ordered"], r["quantity_received"], r["expected_on"]) for r in await conn.fetch(
            """select l.variant_id, o.status, l.quantity_ordered, l.quantity_received, o.expected_on from inventory_purchase_order_line l
                 join inventory_purchase_order o on o.id = l.order_id where l.variant_id is not null and o.status = any($1::text[])""", list(orders.OPEN_STATUSES))])

    inputs: list[VariantInput] = []
    by_key: dict[str, asyncpg.Record] = {}
    for v in variants:
        key = str(v["id"])
        by_key[key] = v
        snap = latest.get(key)
        total = totals.get(key)
        inputs.append(VariantInput(
            key=key, available=int(snap["available"]) + arrived.get(key, 0) if snap else 0, incoming=int(snap["incoming"]) if snap else 0, tracked=v["tracked"], stock_known=snap is not None,
            listed_on=v["listed_on"], snapshots=snaps.get(key, {}), sales=sales.get(key, {}), units_all=int(total["units"]) if total else 0, revenue_minor=int(total["revenue"]) if total else 0,
            lead_time_days=v["lead_time_days"], lead_time_sd_days=float(v["lead_time_sd_days"] or 0.0), moq=v["moq"], pack_size=v["pack_size"],
            promos=tuple(promos.get(None, [])) + tuple(promos.get(key, [])), arrivals=tuple(arrivals.get(key, [])),
            # a sale dated after the last stock reading was read since, so the days are known up to it
            sales_through=max([snap["observed_on"]] + [day + timedelta(days=1) for day in sales.get(key, {})]) if snap else None))
    return inputs, by_key


async def make_plan(conn: asyncpg.Connection, tenant_id: str, as_of: date, params: PlanParams | None = None) -> tuple[str, list[PlanRow]]:
    """Work the plan out from what is stored, keep it (one run for a tenant and an as-of date; running it again replaces that run) and return its id and rows."""
    params = params or PlanParams()
    # one run for a tenant and a day, replaced whole: two presses of Recalculate at the same moment are taken one after the other
    await conn.execute("select pg_advisory_xact_lock(hashtextextended('inventory_plan:' || $1, 0))", str(tenant_id))
    inputs, by_key = await load_inputs(conn, as_of, params)
    rows = model.plan_all(inputs, as_of, params)
    items = {i.key: i for i in inputs}
    read_on = {str(r["variant_id"]): r["observed_on"] for r in await conn.fetch(
        "select distinct on (variant_id) variant_id, observed_on from inventory_snapshot where observed_on <= $1 order by variant_id, observed_on desc", as_of)}
    fallback_currency = await _currency(conn)
    sold_in = {str(r["variant_id"]): r["currency"] for r in await conn.fetch(
        "select variant_id, max(currency) as currency from inventory_order_line where variant_id is not null group by variant_id")}
    await conn.execute("delete from inventory_plan_run where as_of = $1", as_of)
    run_id = await conn.fetchval(
        "insert into inventory_plan_run (tenant_id, as_of, params, variants) values ($1::uuid, $2, $3::jsonb, $4) returning id", tenant_id, as_of, json.dumps(params.as_json()), len(rows))
    for r in rows:
        v = by_key[r.key]
        item = items[r.key]
        await conn.execute(
            """insert into inventory_plan_line (tenant_id, run_id, variant_id, product_title, variant_title, sku, supplier_id, supplier_name, status, available, incoming, velocity,
                   velocity_sd, counted_days, out_days, unknown_days, window_days, units_recent, units_prior, units_all, trend_ratio, revenue_minor, currency, cover_days,
                   forecast_cover_days, stockout_date, promo_factor, lead_time_days, lead_time_sd_days, safety_stock, reorder_point, needs_reorder, suggested_qty,
                   unit_cost_minor, abc_class, label, stock_read_on, shortage, inbound_source, inbound_expected_on, inbound_late, cost_currency)
               values ($1::uuid, $2::uuid, $3::uuid, $4, $5, $6, $7::uuid, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, $19, $20, $21, $22, $23, $24, $25, $26, $27, $28,
                       $29, $30, $31, $32, $33, $34, $35, $36, $37, $38, $39, $40, $41, $42)""",
            tenant_id, run_id, r.key, v["product_title"], v["variant_title"], v["sku"], v["supplier_id"], v["supplier_name"], r.status, r.available, r.incoming,
            r.velocity.mean, r.velocity.sd, r.velocity.counted_days, r.velocity.out_days, r.velocity.unknown_days, r.velocity.window_days, r.velocity.units,
            r.prior_velocity.units, item.units_all, r.trend_ratio, item.revenue_minor, sold_in.get(r.key) or fallback_currency or v["currency"], r.cover_days, r.forecast_cover_days, r.stockout_date,
            r.promo_factor, r.lead_time_days, r.lead_time_sd_days, r.safety_stock, r.reorder_point, r.needs_reorder, r.suggested_qty, v["unit_cost_minor"], r.abc_class, r.label, read_on.get(r.key),
            alerts.shortage_kind(r.status, r.velocity.mean, r.available, r.lead_time_days, r.alert_cover_days, r.forecast_cover_days), r.inbound_source, r.inbound_expected_on, r.inbound_late,
            v["currency"] if v["unit_cost_minor"] is not None else None)
    return str(run_id), rows


async def recalculate(conn: asyncpg.Connection, tenant_id: str, today: date) -> tuple[date, int]:
    """Work the plan out again as of `today` with the settings of the last run, so the orders, receipts and promotions entered since then count. LookupError when no plan was ever made."""
    last = await conn.fetchrow("select as_of, params from inventory_plan_run order by as_of desc limit 1")
    if last is None:
        raise LookupError("no stored inventory plan: run the plan first")
    stored = json.loads(last["params"]) if isinstance(last["params"], str) else dict(last["params"])
    known = {f.name for f in fields(PlanParams)}
    # a plan made for a later day (a backfill, a demo) is worked out again for that day, so the newest plan is the one replaced
    as_of = max(today, last["as_of"])
    _, rows = await make_plan(conn, tenant_id, as_of, PlanParams(**{k: v for k, v in stored.items() if k in known}))
    return as_of, len(rows)


async def _currency(conn: asyncpg.Connection) -> str | None:
    """The currency of the sales (stores selling in another currency are left unread), for a variant that has sold nothing yet."""
    return await conn.fetchval("select currency from inventory_order_line limit 1")


async def snapshot_series(conn: asyncpg.Connection, as_of: date) -> dict[str, dict[date, int]]:
    """Every variant's available quantity by snapshot day up to `as_of`, for the restock dates the alerts key on."""
    series: dict[str, dict[date, int]] = defaultdict(dict)
    for r in await conn.fetch("select variant_id, observed_on, available from inventory_snapshot where observed_on <= $1 order by observed_on", as_of):
        series[str(r["variant_id"])][r["observed_on"]] = int(r["available"])
    return series


async def plan_lines(conn: asyncpg.Connection, as_of: date | None = None) -> list[asyncpg.Record]:
    """The stored plan lines of a run, in the order a planner reads them: what needs ordering first, then the soonest to run out."""
    if as_of is None:
        as_of = await conn.fetchval("select max(as_of) from inventory_plan_run")
        if as_of is None:
            return []
    return await conn.fetch(
        """select l.*, r.as_of from inventory_plan_line l join inventory_plan_run r on r.id = l.run_id where r.as_of = $1
            order by l.needs_reorder desc, l.cover_days nulls last, l.product_title, l.variant_title""", as_of)


async def workbook_inputs(conn: asyncpg.Connection, as_of: date | None = None, *, service_level: float | None = None, review_days: int | None = None,
                          promo_factor: float | None = None, promo_from: date | None = None, promo_to: date | None = None) -> workbook.WorkbookInputs:
    """What the plan workbook is built from: the stored plan of `as_of` (the latest when none), with the service level and review period the plan was run with unless others are given.
    The promotion is one factor and window for every variant: the one given, else the largest promotion entered for all variants that has not ended, else none (a factor of 1)."""
    run = await conn.fetchrow("select * from inventory_plan_run where as_of = $1" if as_of else "select * from inventory_plan_run order by as_of desc limit 1", *([as_of] if as_of else []))
    if run is None:
        raise LookupError("no stored inventory plan: run the plan first")
    stored = json.loads(run["params"]) if isinstance(run["params"], str) else dict(run["params"])
    plan_day = run["as_of"]
    notes: list[str] = []
    given = {"a factor": promo_factor, "a start date": promo_from, "an end date": promo_to}
    missing = [name for name, value in given.items() if value is None]
    if missing and len(missing) < len(given):
        # a date or a factor given alone would otherwise be dropped or guessed at, without a word to the person who gave it
        raise ValueError("A promotion needs %s as well, or leave all three empty." % " and ".join(missing))
    if not missing and promo_to < promo_from:
        raise ValueError("The promotion cannot end before it starts.")
    if promo_factor is None:
        entered = await conn.fetchrow("select factor, starts_on, ends_on from inventory_promo where variant_id is null and ends_on >= $1 order by factor desc, starts_on limit 1", plan_day)
        promo_factor, promo_from, promo_to = (entered["factor"], entered["starts_on"], entered["ends_on"]) if entered else (1.0, plan_day, plan_day)
    if await conn.fetchval("select count(*) from inventory_promo where variant_id is not null and ends_on >= $1", plan_day):
        notes.append("A promotion entered in the hub for a single variant is not in this file: the promotion on this sheet applies to every variant.")
    # this server can be running before migration 033 is applied to its database: the workbook is then made as before it, with nothing counted as ordered since
    counted = await conn.fetchval("select to_regprocedure('inventory_plan_still_to_order(uuid)') is not null")
    ordered = ("s.ordered_since", "join inventory_plan_still_to_order($1) s on s.line_id = l.id") if counted else ("0 as ordered_since", "")
    lines = await conn.fetch(
        """select l.*, v.moq, v.pack_size, %s from inventory_plan_line l join inventory_variant v on v.id = l.variant_id
             %s where l.run_id = $1 order by l.product_title, l.variant_title, l.id""" % ordered, run["id"])
    # goods on an order placed since the plan was run are on the way too, so the workbook's formulas do not order them again
    lines = [{**dict(line), "incoming": line["incoming"] + line["ordered_since"]} for line in lines]
    left_out = sum(1 for l in lines if l["status"] not in ("ok", "no_supplier"))
    if left_out:
        notes.append("%d variant(s) are left out: the shop does not track their stock or no stock reading exists." % left_out)
    return workbook.inputs_from_lines(lines, as_of=plan_day, service_level=service_level if service_level is not None else stored.get("service_level", 0.95),
                                      review_days=review_days if review_days is not None else stored.get("review_days", 14), promo_factor=promo_factor,
                                      promo_start=promo_from, promo_end=promo_to, notes=notes)
