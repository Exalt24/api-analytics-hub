/**
 * What the Inventory page shows: the plan the Python side stored for a tenant (migrations/020, app/inventory),
 * read as plain values. The page never works a plan out and never calls Shopify: velocity, cover, reorder
 * points, classes and shortages were decided when the plan was stored, so the page, the alerts and the purchase
 * order file all read the same numbers.
 */
import { sql } from "kysely";
import type { TenantTx } from "@/lib/server/db";

export type Label = "best_seller" | "rising" | "slow_mover" | "steady";
export type Shortage = "out_of_stock" | "cover_below_lead_time" | "stockout_projected";
export type LineStatus = "ok" | "no_supplier" | "untracked" | "no_stock_reading";

export type PlanLine = {
  variantId: string;
  product: string;
  variant: string;
  sku: string | null;
  supplier: string | null;
  status: LineStatus;
  stockReadOn: string | null;
  available: number;
  incoming: number;
  velocity: number;
  velocitySd: number;
  countedDays: number;
  outDays: number;
  unknownDays: number;
  windowDays: number;
  unitsRecent: number;
  unitsPrior: number;
  trendRatio: number | null;
  revenueMinor: bigint;
  currency: string | null;
  /** The currency of the unit cost, which need not be the one the sales are in. */
  costCurrency?: string | null;
  coverDays: number | null;
  forecastCoverDays: number | null;
  stockoutDate: string | null;
  leadTimeDays: number | null;
  safetyStock: number | null;
  reorderPoint: number | null;
  needsReorder: boolean;
  /** What is still to order: the plan's quantity less what was ordered since the plan ran (migrations/033). */
  suggestedQty: number;
  /** Units on orders placed since the plan ran, which its stock figures therefore do not hold. */
  orderedSince: number;
  /** An open order left less than the supplier's smallest order unordered, so nothing is suggested (migrations/072). */
  slightlyShort?: { by: number; smallest: number };
  /** Units recorded as received since the plan ran, and how many of `orderedSince` are still to arrive. */
  receivedSince: number;
  openSince: number;
  unitCostMinor: bigint | null;
  abcClass: "A" | "B" | "C";
  label: Label;
  shortage: Shortage | null;
  /** Where `incoming` came from (the open purchase orders, Shopify, or neither), the earliest date an open order is expected, and whether one is past its date. */
  inboundSource: "orders" | "shopify" | "none";
  inboundExpectedOn: string | null;
  inboundLate: boolean;
  /** The date the plan was worked out with, when an order's expected date has moved since. */
  inboundWas?: string | null;
  /** Units the plan counted as inbound that were on an order cancelled since: the suggested quantity does not allow for their loss until the plan is recalculated. */
  inboundCancelled?: number;
  /** Units taken back from a receipt since the plan ran that the plan had counted as on hand: its stock, shortage and quantity count goods that are not there. */
  takenBackSince?: number;
};

export type PlanAlert = { kind: Shortage; eventRef: string; asOf: string; sku: string | null; product: string; raisedAt: string };

/** A promotion a person entered. `name` is null for one that covers every variant. */
export type PlanPromo = { id: string; name: string | null; sku: string | null; startsOn: string; endsOn: string; factor: number; note: string | null };

export type PlanData = {
  tenantName: string;
  asOf: string;
  lines: PlanLine[];
  alerts: PlanAlert[];
  promos: PlanPromo[];
  /** Why a plan has no variants: the store was disconnected, or none is connected. */
  noStore?: "disconnected" | "none";
};

export class NoPlanError extends Error {
  constructor() {
    super("no stored inventory plan");
    this.name = "NoPlanError";
  }
}

/** The name a person sees for a variant: the product, and the variant when it is not the only one. */
export function displayName(line: Pick<PlanLine, "product" | "variant">): string {
  return line.variant === "" || line.variant === "Default Title" ? line.product : `${line.product} - ${line.variant}`;
}

/** The inbound date of a line: the orders' own when it has moved since the plan was worked out, with the plan's kept in `inboundWas`. */
function datedNow(now: string | null | undefined, planned: string | null, late: boolean, asOf: string): Pick<PlanLine, "inboundExpectedOn" | "inboundLate" | "inboundWas"> {
  if (!now || now === planned) return { inboundExpectedOn: planned, inboundLate: late };
  return { inboundExpectedOn: now, inboundLate: now < asOf, inboundWas: planned };
}

/**
 * Read the latest stored plan for the tenant `trx` is scoped to. There is no tenant filter in the query: `trx`
 * came from `withTenant`, so row level security returns only that tenant's rows.
 */
export async function readPlan(trx: TenantTx): Promise<PlanData> {
  const tenant = await trx.selectFrom("tenant").select("name").executeTakeFirst();
  if (!tenant) throw new Error("tenant not visible to this transaction");
  const run = await trx
    .selectFrom("inventory_plan_run")
    .select(["id"])
    .select(sql<string>`to_char(as_of, 'YYYY-MM-DD')`.as("asOf"))
    .orderBy("as_of", "desc")
    .limit(1)
    .executeTakeFirst();
  if (!run) throw new NoPlanError();

  const rows = await trx
    .selectFrom("inventory_plan_line as l")
    .selectAll("l")
    .select([
      sql<string | null>`to_char(l.stock_read_on, 'YYYY-MM-DD')`.as("stockReadOn"),
      sql<string | null>`to_char(l.stockout_date, 'YYYY-MM-DD')`.as("stockoutDate"),
      sql<string | null>`to_char(l.inbound_expected_on, 'YYYY-MM-DD')`.as("inboundExpectedOn"),
    ])
    .where("l.run_id", "=", run.id)
    .execute();

  const since = await sql<{ line_id: string; ordered_since: number; still_to_order: number }>`
    select line_id, ordered_since, still_to_order from inventory_plan_still_to_order(${run.id}::uuid)`.execute(trx);
  const left = new Map(since.rows.map((s) => [String(s.line_id), s]));
  const slight = await sql<{ line_id: string; short_by: number; smallest_order: number }>`
    select line_id, short_by, smallest_order from inventory_plan_slightly_short(${run.id}::uuid)`.execute(trx);
  const short = new Map(slight.rows.map((s) => [String(s.line_id), { by: s.short_by, smallest: s.smallest_order }]));
  // what came in after the plan ran, and how much of it was on an order placed after the plan ran
  const arrived = await sql<{ variant_id: string; units: number; of_new_orders: number }>`
    select l.variant_id::text as variant_id, sum((e.detail->>'quantity')::integer)::integer as units,
           coalesce(sum((e.detail->>'quantity')::integer) filter (where exists (
             select 1 from inventory_po_event o where o.order_id = e.order_id and o.kind = 'status' and o.to_status = 'ordered' and o.created_at > r.created_at
                and o.detail->>'by_correction' is distinct from 'true')), 0)::integer as of_new_orders
      from inventory_plan_run r
      join inventory_po_event e on e.tenant_id = r.tenant_id and e.kind = 'receipt' and coalesce((e.detail->>'receipt_at')::timestamptz, e.created_at) > r.created_at
      join inventory_purchase_order_line l on l.id = (e.detail->>'line_id')::bigint
     where r.id = ${run.id}::uuid
     group by l.variant_id`.execute(trx);
  const came = new Map(arrived.rows.map((a) => [a.variant_id, a]));
  // a receipt the plan added to the stock, then taken back: the receipt is older than the plan and newer than the stock reading it was added to, as app/inventory/store.py counts it
  const undone = await sql<{ variant_id: string; units: number }>`
    select l.variant_id::text as variant_id, -sum((e.detail->>'quantity')::integer)::integer as units
      from inventory_plan_run r
      join inventory_po_event e on e.tenant_id = r.tenant_id and e.kind = 'receipt' and e.detail->>'correction' = 'true' and e.created_at > r.created_at
                                and (e.detail->>'receipt_at')::timestamptz <= r.created_at
      join inventory_purchase_order_line l on l.id = (e.detail->>'line_id')::bigint
      join lateral (select s.synced_at from inventory_snapshot s where s.variant_id = l.variant_id and s.observed_on <= r.as_of order by s.observed_on desc limit 1) counted on true
     where r.id = ${run.id}::uuid and (e.detail->>'receipt_at')::timestamptz > counted.synced_at
     group by l.variant_id`.execute(trx);
  const tookBack = new Map(undone.rows.map((u) => [u.variant_id, u.units]));
  // what the orders the plan counted as inbound still have open, and when they are expected now: goods that have arrived, an order cancelled and a supplier's new
  // date are all true before the plan is worked out again. Counted means placed before the plan ran and, at that time, not yet finished.
  const expected = await sql<{ variant_id: string; due: string | null; open: number; cancelled: number }>`
    select l.variant_id::text as variant_id,
           to_char(min(o.expected_on) filter (where o.status not in ('received', 'cancelled') and l.quantity_ordered > l.quantity_received), 'YYYY-MM-DD') as due,
           coalesce(sum(greatest(l.quantity_ordered - l.quantity_received, 0)) filter (where o.status not in ('received', 'cancelled')), 0)::integer as open,
           coalesce(sum(greatest(l.quantity_ordered - l.quantity_received, 0)) filter (where o.status = 'cancelled'), 0)::integer as cancelled
      from inventory_plan_run r
      join inventory_purchase_order o on o.tenant_id = r.tenant_id and o.status <> 'draft' and o.ordered_on is not null
      join inventory_purchase_order_line l on l.order_id = o.id and l.variant_id is not null
     where r.id = ${run.id}::uuid
       and not exists (select 1 from inventory_po_event e where e.order_id = o.id and e.kind = 'status' and e.to_status = 'ordered' and e.created_at > r.created_at
                          and e.detail->>'by_correction' is distinct from 'true')
       and (o.status not in ('received', 'cancelled') or exists (select 1 from inventory_po_event e where e.order_id = o.id and e.created_at > r.created_at))
     group by l.variant_id`.execute(trx);
  const due = new Map(expected.rows.map((e) => [e.variant_id, e]));
  const lines: PlanLine[] = rows.map((r) => {
    const variant = String(r.variant_id);
    const counted = r.inbound_source === "orders" ? due.get(variant) : undefined;
    const incoming = counted ? Math.min(Number(r.incoming), counted.open) : Number(r.incoming);
    const nothing = counted?.open === 0;
    const lost = counted ? Math.min(counted.cancelled, Number(r.incoming) - incoming) : 0;
    return {
      variantId: r.variant_id,
      product: r.product_title,
      variant: r.variant_title,
      sku: r.sku,
      supplier: r.supplier_name,
      status: r.status,
      stockReadOn: r.stockReadOn,
      available: Number(r.available),
      incoming,
      velocity: r.velocity,
      velocitySd: r.velocity_sd,
      countedDays: r.counted_days,
      outDays: r.out_days,
      unknownDays: r.unknown_days,
      windowDays: r.window_days,
      unitsRecent: r.units_recent,
      unitsPrior: r.units_prior,
      trendRatio: r.trend_ratio,
      revenueMinor: BigInt(r.revenue_minor),
      currency: r.currency === null ? null : r.currency.trim(),
      // a plan made before the two were kept apart holds the cost's currency in `currency`
      costCurrency: (r.cost_currency ?? r.currency)?.trim() ?? null,
      coverDays: r.cover_days,
      forecastCoverDays: r.forecast_cover_days,
      stockoutDate: r.stockoutDate,
      leadTimeDays: r.lead_time_days,
      safetyStock: r.safety_stock,
      reorderPoint: r.reorder_point,
      needsReorder: r.needs_reorder,
      suggestedQty: left.get(String(r.id))?.still_to_order ?? r.suggested_qty,
      orderedSince: left.get(String(r.id))?.ordered_since ?? 0,
      receivedSince: came.get(String(r.variant_id))?.units ?? 0,
      openSince: Math.max((left.get(String(r.id))?.ordered_since ?? 0) - (came.get(String(r.variant_id))?.of_new_orders ?? 0), 0),
      unitCostMinor: r.unit_cost_minor === null ? null : BigInt(r.unit_cost_minor),
      abcClass: r.abc_class,
      label: r.label,
      shortage: r.shortage,
      inboundSource: r.inbound_source,
      ...(lost > 0 ? { inboundCancelled: lost } : {}),
      ...((tookBack.get(variant) ?? 0) > 0 ? { takenBackSince: tookBack.get(variant) } : {}),
      ...(short.has(String(r.id)) && r.status === "ok" && r.needs_reorder ? { slightlyShort: short.get(String(r.id)) } : {}),
      ...(nothing ? { inboundExpectedOn: null, inboundLate: false } : datedNow(counted?.due, r.inboundExpectedOn, r.inbound_late, run.asOf)),
    };
  });
  lines.sort(compareLines);

  const alertRows = await trx
    .selectFrom("inventory_alert as a")
    .innerJoin("inventory_variant as v", "v.id", "a.variant_id")
    .select(["a.kind as kind", "a.event_ref as eventRef", "v.sku as sku", "v.product_title as product"])
    .select([
      sql<string>`to_char(a.as_of, 'YYYY-MM-DD')`.as("asOf"),
      sql<string>`to_char(a.created_at at time zone 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"')`.as("raisedAt"),
    ])
    .orderBy("a.id", "desc")
    .limit(50)
    .execute();

  const promoRows = await trx
    .selectFrom("inventory_promo as p")
    .leftJoin("inventory_variant as v", "v.id", "p.variant_id")
    .select(["p.id as id", "p.factor as factor", "p.note as note", "v.sku as sku", "v.product_title as name"])
    .select([sql<string>`to_char(p.starts_on, 'YYYY-MM-DD')`.as("startsOn"), sql<string>`to_char(p.ends_on, 'YYYY-MM-DD')`.as("endsOn")])
    .orderBy("p.starts_on", "desc")
    .orderBy("p.id")
    .limit(100)
    .execute();
  const promos: PlanPromo[] = promoRows.map((r) => ({ ...r, factor: Number(r.factor) }));

  // stock is read from Shopify only (app/api/inventory.py), and a plan with no variants says why when there is no store to read
  let noStore: PlanData["noStore"];
  if (lines.length === 0) {
    const shops = await sql<{ status: string }>`select status from platform_connection where platform = 'shopify'`.execute(trx);
    if (shops.rows.every((s) => s.status === "revoked")) noStore = shops.rows.length > 0 ? "disconnected" : "none";
  }

  return { tenantName: tenant.name, asOf: run.asOf, lines, alerts: alertRows, promos, ...(noStore ? { noStore } : {}) };
}

const SHORTAGE_RANK: Record<Shortage, number> = { out_of_stock: 0, cover_below_lead_time: 1, stockout_projected: 2 };

/** The order a planner reads the table in: shortages first (most urgent kind first), then what needs ordering, then the least cover, then by name. */
export function compareLines(a: PlanLine, b: PlanLine): number {
  const sa = a.shortage === null ? 9 : SHORTAGE_RANK[a.shortage];
  const sb = b.shortage === null ? 9 : SHORTAGE_RANK[b.shortage];
  if (sa !== sb) return sa - sb;
  if (a.needsReorder !== b.needsReorder) return a.needsReorder ? -1 : 1;
  const ca = a.coverDays ?? Number.POSITIVE_INFINITY;
  const cb = b.coverDays ?? Number.POSITIVE_INFINITY;
  if (ca !== cb) return ca - cb;
  return displayName(a).localeCompare(displayName(b)) || a.variantId.localeCompare(b.variantId);
}

export type PlanSummary = {
  variants: number;
  shortages: number;
  toReorder: number;
  bestSellers: number;
  rising: number;
  slowMovers: number;
};

export function summarise(lines: readonly PlanLine[]): PlanSummary {
  return {
    variants: lines.length,
    shortages: lines.filter((l) => l.shortage !== null).length,
    toReorder: lines.filter((l) => l.needsReorder && l.suggestedQty > 0).length,
    bestSellers: lines.filter((l) => l.label === "best_seller").length,
    rising: lines.filter((l) => l.label === "rising").length,
    slowMovers: lines.filter((l) => l.label === "slow_mover").length,
  };
}
