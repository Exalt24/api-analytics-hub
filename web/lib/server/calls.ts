/**
 * What the Inventory and Reports pages ask this server to do. app/api/calls/[name]/route.ts runs these for the browser (lib/call.ts).
 *
 * Each takes `unknown`, because the address can be POSTed to directly and the body is whatever the caller sent; Zod
 * (lib/inventory/input.ts, lib/report/input.ts) decides what it is. The key in the request names the tenant, and nothing here
 * accepts a tenant id.
 */
import { z } from "zod";
import type { Account } from "@/lib/account";
import { addPromotion, loadPlan, removePromotion, runOrderExport, runPoExport, type PlanResult, type PromoResult } from "@/lib/inventory/export";
import { correctReceipt, createOrder, createShortOrder, downloadWorkbook, editOrder, loadOrders, moveOrder, recalculatePlan, receiveOrder, setExpectedDate, type OrdersResult, type RecalculateResult } from "@/lib/inventory/orders";
import type { ExportActionResult, UploadActionResult } from "@/lib/report/action-types";
import { runExport } from "@/lib/report/export";
import type { Format } from "@/lib/report/input";
import { modelFromEnv } from "@/lib/report/summary";
import { makeS3Client, s3ConfigFromEnv } from "@/lib/s3/presign";
import { createUpload } from "@/lib/s3/upload";
import { AuthError, resolvePrincipal } from "@/lib/server/auth";
import { getDb, withTenant, type Db } from "@/lib/server/db";

const NOT_SET_UP = "Inventory is not set up on this server.";
const ORDERS_NOT_SET_UP = "Purchase orders are not set up on this server.";
const REPORTS_NOT_SET_UP = "Reports are not set up on this server.";

/** The database, or the refusal that says which part of the product has none. */
async function withDb<T>(missing: string, run: (db: Db) => Promise<T>): Promise<T | { ok: false; code: "failed"; message: string }> {
  let db: Db;
  try {
    db = await getDb();
  } catch {
    return { ok: false, code: "failed", message: missing };
  }
  return run(db);
}

const ACCOUNT = z.object({ apiKey: z.string().min(8).max(200) });

/** Whether a key is accepted and which role it has, for the pages that read the database through this server. */
async function account(raw: unknown): Promise<Account> {
  const parsed = ACCOUNT.safeParse(raw);
  if (!parsed.success) return { state: "refused" };
  try {
    const db = await getDb();
    const principal = await resolvePrincipal(db, parsed.data.apiKey);
    const tenant = await withTenant(db, principal.tenantId, (trx) => trx.selectFrom("tenant").select(["name", "slug"]).executeTakeFirst());
    return { state: "ok", role: principal.role, name: tenant?.name, slug: tenant?.slug, downloads: principal.downloads, reportsFrom: principal.reportsFrom };
  } catch (err) {
    return err instanceof AuthError ? { state: "refused" } : { state: "unchecked" };
  }
}

async function exportAs(raw: unknown, format: Format): Promise<ExportActionResult> {
  return withDb<ExportActionResult>(REPORTS_NOT_SET_UP, async (db) => {
    const result = await runExport({ db, model: modelFromEnv() }, raw, format);
    if (!result.ok) return result;
    return {
      ok: true,
      filename: result.filename,
      mimeType: result.mimeType,
      base64: result.bytes.toString("base64"),
      ...(result.summary
        ? { summary: { source: result.summary.source, ...(result.summary.fallbackReason ? { fallbackReason: result.summary.fallbackReason } : {}) } }
        : {}),
    };
  });
}

function upload(raw: unknown): Promise<UploadActionResult> {
  return withDb<UploadActionResult>(REPORTS_NOT_SET_UP, (db) => {
    const config = s3ConfigFromEnv();
    return createUpload({ db, s3: config ? { client: makeS3Client(config), config } : null }, raw);
  });
}

export const CALLS: Record<string, (raw: unknown) => Promise<unknown>> = {
  account,
  loadPlan: (raw) => withDb<PlanResult>(NOT_SET_UP, (db) => loadPlan({ db }, raw)),
  addPromo: (raw) => withDb<PromoResult>(NOT_SET_UP, (db) => addPromotion({ db }, raw)),
  removePromo: (raw) => withDb<PromoResult>(NOT_SET_UP, (db) => removePromotion({ db }, raw)),
  exportPurchaseOrders: (raw) => withDb<ExportActionResult>(NOT_SET_UP, (db) => runPoExport({ db }, raw)),
  loadOrders: (raw) => withDb<OrdersResult>(ORDERS_NOT_SET_UP, (db) => loadOrders({ db }, raw)),
  createOrder: (raw) => withDb<OrdersResult>(ORDERS_NOT_SET_UP, (db) => createOrder({ db }, raw)),
  createShortOrder: (raw) => withDb<OrdersResult>(ORDERS_NOT_SET_UP, (db) => createShortOrder({ db }, raw)),
  moveOrder: (raw) => withDb<OrdersResult>(ORDERS_NOT_SET_UP, (db) => moveOrder({ db }, raw)),
  setExpectedDate: (raw) => withDb<OrdersResult>(ORDERS_NOT_SET_UP, (db) => setExpectedDate({ db }, raw)),
  receiveOrder: (raw) => withDb<OrdersResult>(ORDERS_NOT_SET_UP, (db) => receiveOrder({ db }, raw)),
  correctReceipt: (raw) => withDb<OrdersResult>(ORDERS_NOT_SET_UP, (db) => correctReceipt({ db }, raw)),
  editOrder: (raw) => withDb<OrdersResult>(ORDERS_NOT_SET_UP, (db) => editOrder({ db }, raw)),
  exportOrder: (raw) => withDb<ExportActionResult>(ORDERS_NOT_SET_UP, (db) => runOrderExport({ db }, raw)),
  // these two come from the backend, which authenticates the key itself, so no database is needed here
  recalculatePlan: (raw): Promise<RecalculateResult> => recalculatePlan({}, raw),
  downloadWorkbook: (raw): Promise<ExportActionResult> => downloadWorkbook({}, raw),
  exportCsv: (raw) => exportAs(raw, "csv"),
  exportXlsx: (raw) => exportAs(raw, "xlsx"),
  exportPdf: (raw) => exportAs(raw, "pdf"),
  createUploadUrl: upload,
};
