/**
 * The three things the Inventory page does, start to finish and with no Next.js in them so the tests can call them directly:
 * read the stored plan, enter a promotion, and write the purchase order drafts as CSV, Excel or a paste for Google Sheets.
 * The calls in lib/server/calls.ts are thin wrappers. The files reuse the Reports page's own code: the same
 * CSV cell quoting (`csvCell`, which also defuses a formula), the same money text and the same ExcelJS workbook style, and the
 * same result type the download helper already understands.
 */
import ExcelJS from "exceljs";
import { AuthError, requireDownloads, resolvePrincipal } from "@/lib/server/auth";
import { withTenant, type Db, type TenantTx } from "@/lib/server/db";
import { NoPlanError, readPlan } from "@/lib/inventory/data";
import { recalculatePlan, type WorkbookDeps } from "@/lib/inventory/orders";
import { NO_PLAN } from "@/lib/inventory/format";
import { PO_EXTENSION, PO_MIME, orderRef, orderExportSchema, planRequestSchema, poRequestSchema, promoRemoveSchema, promoRequestSchema, type PoFormat } from "@/lib/inventory/input";
import { PO_HEADER, buildPurchaseOrders, poRows, type PurchaseOrder } from "@/lib/inventory/po";
import { toView, type PlanView } from "@/lib/inventory/view";
import { csvCell } from "@/lib/report/csv";
import { plainAmount } from "@/lib/report/format";
import { sql } from "kysely";
import type { ExportActionResult } from "@/lib/report/action-types";

export type InventoryCode = "invalid_input" | "unauthorized" | "forbidden" | "no_plan" | "duplicate" | "failed";
export type InventoryFailure = { ok: false; code: InventoryCode; message: string; fieldErrors?: Record<string, string[]> };
export type PlanResult = { ok: true; plan: PlanView } | InventoryFailure;
/** `replanned` is said only of a removal the stored plan had counted: true once the plan has been worked out again without the promotion. */
export type PromoResult = { ok: true; promoId: string; replanned?: boolean } | InventoryFailure;
export type InventoryDeps = WorkbookDeps & { db: Db; today?: () => string };

function fieldErrorsOf(issues: readonly { path: readonly PropertyKey[]; message: string }[]): Record<string, string[]> {
  const out: Record<string, string[]> = {};
  for (const issue of issues) (out[issue.path.map(String).join(".") || "request"] ??= []).push(issue.message);
  return out;
}

function invalid(issues: readonly { path: readonly PropertyKey[]; message: string }[]): InventoryFailure {
  return { ok: false, code: "invalid_input", message: issues[0]?.message ?? "The request is not valid.", fieldErrors: fieldErrorsOf(issues) };
}

function failureOf(err: unknown): InventoryFailure {
  if (err instanceof AuthError) return { ok: false, code: err.status === 403 ? "forbidden" : "unauthorized", message: err.message };
  if (err instanceof NoPlanError) return { ok: false, code: "no_plan", message: NO_PLAN };
  return { ok: false, code: "failed", message: "The request failed. Try again." };
}

/** The latest stored plan for the key's tenant, shaped for the page. */
export async function loadPlan(deps: InventoryDeps, raw: unknown): Promise<PlanResult> {
  const parsed = planRequestSchema.safeParse(raw);
  if (!parsed.success) return invalid(parsed.error.issues);
  try {
    const principal = await resolvePrincipal(deps.db, parsed.data.apiKey);
    const plan = await withTenant(deps.db, principal.tenantId, (trx) => readPlan(trx));
    const view = toView(plan);
    // revenue here is every stored month added together, which a key limited to reports from one month must not be handed
    if (principal.reportsFrom) return { ok: true, plan: { ...view, lines: view.lines.map((l) => ({ ...l, revenue: "Not shown for this key", revenueValue: 0 })) } };
    return { ok: true, plan: view };
  } catch (err) {
    return failureOf(err);
  }
}

/** Enter a dated promotion factor. A viewer key may read the plan but not change what it assumes. */
export async function addPromotion(deps: InventoryDeps, raw: unknown): Promise<PromoResult> {
  const parsed = promoRequestSchema.safeParse(raw);
  if (!parsed.success) return invalid(parsed.error.issues);
  const req = parsed.data;
  try {
    const principal = await resolvePrincipal(deps.db, req.apiKey);
    if (principal.role === "viewer") return { ok: false, code: "forbidden", message: "A viewer key cannot enter a promotion." };
    // a plan looks only forward, so days already gone never count: almost always a mistyped year
    if (req.endsOn < (deps.today?.() ?? new Date().toISOString().slice(0, 10))) {
      const message = "Those days are over, so the promotion would never count. Check the year.";
      return { ok: false, code: "invalid_input", message, fieldErrors: { endsOn: [message] } };
    }
    const promoId = await withTenant(deps.db, principal.tenantId, async (trx) => {
      let variantId: string | null = null;
      if (req.sku) {
        const alike = await trx.selectFrom("inventory_variant").select(["id", "sku"]).where(sql<string>`lower(sku)`, "=", req.sku.toLowerCase()).execute();
        // as typed first: two variants may differ only in case
        const exact = alike.filter((v) => v.sku === req.sku);
        const found = exact.length ? exact : alike;
        if (found.length !== 1 || !found[0]) return null;
        variantId = found[0].id;
      }
      // one save at a time for an account, so that two requests arriving together cannot both find nothing and both enter it
      await sql`select pg_advisory_xact_lock(hashtextextended(${`promo:${principal.tenantId}`}, 0))`.execute(trx);
      const same = await trx
        .selectFrom("inventory_promo")
        .select("id")
        .where("variant_id", variantId === null ? "is" : "=", variantId)
        .where("starts_on", "=", req.startsOn)
        .where("ends_on", "=", req.endsOn)
        .where("factor", "=", req.factor)
        .executeTakeFirst();
      if (same) return { duplicate: true } as const;
      const row = await trx
        .insertInto("inventory_promo")
        .values({
          tenant_id: principal.tenantId,
          variant_id: variantId,
          starts_on: req.startsOn,
          ends_on: req.endsOn,
          factor: req.factor,
          note: req.note ? req.note : null,
          entered_by: `api key ${principal.keyId.slice(0, 8)}`,
        })
        .returning("id")
        .executeTakeFirstOrThrow();
      return row.id;
    });
    if (typeof promoId === "object" && promoId !== null) return { ok: false, code: "duplicate", message: "That promotion is already entered." };
    if (promoId === null) return { ok: false, code: "invalid_input", message: "No single variant has that SKU.", fieldErrors: { sku: ["No single variant has that SKU."] } };
    return { ok: true, promoId };
  } catch (err) {
    return failureOf(err);
  }
}

/** Undo a promotion just entered. The same keys that may enter one may take it back, and row level security keeps another tenant's out of reach. */
export async function removePromotion(deps: InventoryDeps, raw: unknown): Promise<PromoResult> {
  const parsed = promoRemoveSchema.safeParse(raw);
  if (!parsed.success) return invalid(parsed.error.issues);
  const req = parsed.data;
  try {
    const principal = await resolvePrincipal(deps.db, req.apiKey);
    if (principal.role === "viewer") return { ok: false, code: "forbidden", message: "A viewer key cannot remove a promotion." };
    const { gone, counted } = await withTenant(deps.db, principal.tenantId, async (trx) => {
      // entered before the latest plan ran and not over by its day, so its quantities were worked out with this promotion
      const planned = await sql<{ counted: boolean }>`
        select exists (select 1 from inventory_promo p, (select as_of, created_at from inventory_plan_run order by as_of desc limit 1) r
                        where p.id = ${req.promoId}::uuid and p.created_at < r.created_at and p.ends_on >= r.as_of) as counted`.execute(trx);
      const removed = await trx.deleteFrom("inventory_promo").where("id", "=", req.promoId).returning("id").executeTakeFirst();
      return { gone: removed, counted: planned.rows[0]?.counted === true };
    });
    if (!gone) return { ok: false, code: "invalid_input", message: "That promotion is already gone." };
    if (!counted) return { ok: true, promoId: req.promoId };
    const again = await recalculatePlan(deps, { apiKey: req.apiKey });
    return { ok: true, promoId: req.promoId, replanned: again.ok };
  } catch (err) {
    return failureOf(err);
  }
}

const TSV_BAD = /[\t\r\n]/g;

/** A paste for Google Sheets: tab separated, one row a line. A tab or a line break inside a cell becomes a space; a leading = + - @ is defused as in the CSV. */
export function buildSheetsPaste(rows: readonly string[][]): string {
  const cell = (c: string, i: number, numeric: boolean): string => {
    const clean = c.replace(TSV_BAD, " ");
    return !numeric && /^[=+\-@]/.test(clean) ? `'${clean}` : clean;
  };
  return rows.map((r, n) => r.map((c, i) => cell(c, i, n > 0 && (i === 4 || i === 5 || i === 6))).join("\t")).join("\r\n") + "\r\n";
}

export function buildPoCsv(rows: readonly string[][]): string {
  return rows.map((r, n) => r.map((c, i) => csvCell(c, n > 0 && (i === 4 || i === 5 || i === 6))).join(",")).join("\r\n") + "\r\n";
}

export async function buildPoXlsx(rows: readonly string[][]): Promise<Buffer> {
  const wb = new ExcelJS.Workbook();
  wb.creator = "api-analytics-hub";
  const sheet = wb.addWorksheet("Purchase orders");
  const [header, ...body] = rows;
  sheet.columns = (header ?? []).map((h, i) => ({ header: h, key: `c${i}`, width: i === 3 ? 40 : 16 }));
  sheet.getRow(1).font = { bold: true };
  for (const r of body) {
    const row = sheet.addRow(r.map((c) => c));
    // quantity and the two amounts; the order number in the last column is text and read as a number came out NaN
    for (const i of [4, 5, 6]) {
      const cellRef = row.getCell(i + 1);
      if (cellRef.value !== "" && cellRef.value !== null) cellRef.value = Number(cellRef.value);
    }
    row.getCell(5).numFmt = "#,##0";
    row.getCell(6).numFmt = "#,##0.00";
    row.getCell(7).numFmt = "#,##0.00";
  }
  return Buffer.from(await wb.xlsx.writeBuffer());
}

export function poFilename(asOf: string, format: PoFormat, supplier?: string, order?: string): string {
  const who = supplier ? `-${supplier.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "")}` : "";
  return `purchase-orders-${asOf}${who}${order ? `-${order}` : ""}.${PO_EXTENSION[format]}`;
}

/** The rows as the file asked for. */
async function fileOf(rows: readonly string[][], format: PoFormat, filename: string): Promise<ExportActionResult> {
  const bytes = format === "csv" ? Buffer.from(buildPoCsv(rows), "utf8") : format === "sheets" ? Buffer.from(buildSheetsPaste(rows), "utf8") : await buildPoXlsx(rows);
  return { ok: true, filename, mimeType: PO_MIME[format], base64: bytes.toString("base64") };
}

type StoredOrder = { supplier_name: string; currency: string | null; expectedOn: string | null };
type StoredLine = { sku: string | null; description: string; quantity_ordered: number; unit_cost_minor: string | number | bigint | null; currency: string | null };

/** A stored order's lines as the same columns a draft has, with its number last. */
function storedRows(order: StoredOrder, lines: readonly StoredLine[], orderId: string, expectedOn: string): string[][] {
  return lines.map((l) => {
    const currency = (l.currency ?? order.currency)?.trim() ?? "";
    const unit = l.unit_cost_minor === null ? null : BigInt(l.unit_cost_minor);
    const money = (minor: bigint | null) => (minor === null ? "" : plainAmount(minor, "minor_currency", currency || null));
    return [order.supplier_name, expectedOn, l.sku ?? "", l.description, String(l.quantity_ordered), money(unit), money(unit === null ? null : unit * BigInt(l.quantity_ordered)), currency, orderRef(orderId)];
  });
}

/**
 * The plan's drafts as rows, with each supplier that has a saved draft order written from that order instead: the quantities a person changed
 * and saved are what goes to the supplier, and the plan's suggestion is no longer true of them.
 */
async function draftRows(trx: TenantTx, orders: readonly PurchaseOrder[]): Promise<string[][]> {
  const saved = await trx
    .selectFrom("inventory_purchase_order as o")
    .select(["o.id", "o.supplier_name", "o.currency"])
    .select(sql<string | null>`to_char(o.expected_on, 'YYYY-MM-DD')`.as("expectedOn"))
    .where("o.status", "=", "draft")
    .execute();
  const bySupplier = new Map(saved.map((o) => [o.supplier_name, o]));
  if (!orders.some((o) => bySupplier.has(o.supplier))) return poRows(orders);
  const rows: string[][] = [[...PO_HEADER, "order_number"]];
  for (const order of orders) {
    const own = bySupplier.get(order.supplier);
    if (!own) {
      rows.push(...poRows([order]).slice(1).map((r) => [...r, ""]));
      continue;
    }
    const lines = await trx.selectFrom("inventory_purchase_order_line as l").selectAll("l").where("l.order_id", "=", own.id).orderBy("l.sku").orderBy("l.id").execute();
    rows.push(...storedRows(own, lines, own.id, own.expectedOn ?? order.expectedOn));
  }
  return rows;
}

/** One stored purchase order, in any state, as the file to send its supplier: the same columns as a draft, with the quantities as ordered. */
export async function runOrderExport(deps: InventoryDeps, raw: unknown): Promise<ExportActionResult> {
  const parsed = orderExportSchema.safeParse(raw);
  if (!parsed.success) return { ok: false, code: "invalid_input", message: "The request is not valid.", fieldErrors: fieldErrorsOf(parsed.error.issues) };
  const req = parsed.data;
  try {
    const principal = await resolvePrincipal(deps.db, req.apiKey);
    requireDownloads(principal);
    const found = await withTenant(deps.db, principal.tenantId, async (trx) => {
      const order = await trx
        .selectFrom("inventory_purchase_order as o")
        .select(["o.supplier_name", "o.currency", "o.status"])
        .select([sql<string | null>`to_char(o.expected_on, 'YYYY-MM-DD')`.as("expectedOn"), sql<string | null>`to_char(o.ordered_on, 'YYYY-MM-DD')`.as("orderedOn")])
        .where("o.id", "=", req.orderId)
        .executeTakeFirst();
      if (!order) return null;
      const lines = await trx.selectFrom("inventory_purchase_order_line as l").selectAll("l").where("l.order_id", "=", req.orderId).orderBy("l.sku").orderBy("l.id").execute();
      return { order, lines };
    });
    if (!found) return { ok: false, code: "no_data", message: "That order was not found." };
    const { order, lines } = found;
    // a cancelled order keeps its file, as a record, and it cannot be taken for one to send: no date is expected, and each line says what became of it
    const cancelled = order.status === "cancelled";
    let rows = [[...PO_HEADER, "order_number"], ...storedRows(order, lines, req.orderId, cancelled ? "" : (order.expectedOn ?? ""))];
    if (cancelled) rows = rows.map((row, i) => [...row, i === 0 ? "status" : `CANCELLED, do not supply (${lines[i - 1].quantity_received} of ${lines[i - 1].quantity_ordered} received)`]);
    const date = order.orderedOn ?? new Date().toISOString().slice(0, 10);
    const name = poFilename(date, req.format, order.supplier_name, `${orderRef(req.orderId)}${cancelled ? "-cancelled" : ""}`);
    return await fileOf(rows, req.format, name.replace(/^purchase-orders-/, "purchase-order-"));
  } catch (err) {
    if (err instanceof AuthError) return { ok: false, code: err.status === 403 ? "forbidden" : "unauthorized", message: err.message };
    return { ok: false, code: "failed", message: "The export failed. Try again." };
  }
}

/** The purchase order drafts of the stored plan, as one file: a CSV, a workbook, or a tab separated paste for Sheets. */
export async function runPoExport(deps: InventoryDeps, raw: unknown): Promise<ExportActionResult> {
  const parsed = poRequestSchema.safeParse(raw);
  if (!parsed.success) return { ok: false, code: "invalid_input", message: "The request is not valid.", fieldErrors: fieldErrorsOf(parsed.error.issues) };
  const req = parsed.data;
  try {
    const principal = await resolvePrincipal(deps.db, req.apiKey);
    requireDownloads(principal);
    const { plan, orders, rows } = await withTenant(deps.db, principal.tenantId, async (trx) => {
      const plan = await readPlan(trx);
      const orders = buildPurchaseOrders(plan.lines, plan.asOf, req.supplier);
      return { plan, orders, rows: await draftRows(trx, orders) };
    });
    if (orders.length === 0) {
      return { ok: false, code: "no_data", message: req.supplier ? `Nothing to order from ${req.supplier}.` : "Nothing needs ordering from a supplier on this plan." };
    }
    // one supplier's file of a saved draft is that order's file, so it carries the number too
    const saved = req.supplier && rows[0].at(-1) === "order_number" ? rows[1]?.at(-1) : undefined;
    return await fileOf(rows, req.format, poFilename(plan.asOf, req.format, req.supplier, saved));
  } catch (err) {
    if (err instanceof AuthError) return { ok: false, code: err.status === 403 ? "forbidden" : "unauthorized", message: err.message };
    if (err instanceof NoPlanError) return { ok: false, code: "no_data", message: NO_PLAN };
    return { ok: false, code: "failed", message: "The export failed. Try again." };
  }
}
