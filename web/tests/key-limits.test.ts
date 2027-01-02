/** A key's own limits (app/access_rules.py) as the web server holds them: the same refusals, in the same words, as the Python API. */
import pg from "pg";
import { afterAll, beforeAll, describe, expect, inject, it, vi } from "vitest";
import { loadPlan, runOrderExport, runPoExport } from "@/lib/inventory/export";
import { createOrder, downloadWorkbook, loadOrders } from "@/lib/inventory/orders";
import { authorizePortal } from "@/lib/portal";
import { runExport } from "@/lib/report/export";
import { createDb, pgDialect, type Db } from "@/lib/server/db";
import { expired } from "@/lib/key-limits";
import { TENANT_A, sha256 } from "./fixtures";

const adminDsn = inject("adminDsn");
const run = describe.skipIf(!adminDsn);

const NO_FILES = "aah_limits_no_downloads_key_01";
const RECENT = "aah_limits_from_november_key_02";
const EXPIRED = "aah_limits_expired_key_000003";
const DOWNLOADS_OFF = "Downloads are off for this key.";
const LATER_MONTH = "This key sees reports from a later month.";
const NOW = () => new Date("2026-11-09T00:00:00Z");
const ORDER_ID = "00000000-0000-4000-8000-000000000009";

run("a key with limits of its own", () => {
  let db: Db;
  let admin: pg.Client;
  beforeAll(async () => {
    db = createDb(pgDialect(adminDsn, 3));
    admin = new pg.Client({ connectionString: adminDsn });
    await admin.connect();
    for (const [key, downloads, from, stops] of [
      [NO_FILES, false, null, null],
      [RECENT, true, "2026-11", null],
      [EXPIRED, true, null, "2020-01-01"],
    ] as const) {
      await admin.query("insert into api_key (tenant_id, key_hash, label, role, downloads, reports_from, stops_on) values ($1, $2, 'limited', 'operator', $3, $4, $5)", [TENANT_A, sha256(key), downloads, from, stops]);
    }
  });
  afterAll(async () => {
    await admin.query("delete from api_key where label = 'limited'");
    await admin.end();
    await db.destroy();
  });

  const report = (apiKey: string, month = "2026-10") => runExport({ db, model: null, now: NOW }, { apiKey, month, format: "csv", includeSummary: false });

  it("takes no report file when downloads are off, and none for a month before its first", async () => {
    expect(await report(NO_FILES)).toMatchObject({ ok: false, code: "forbidden", message: DOWNLOADS_OFF });
    expect(await report(RECENT)).toMatchObject({ ok: false, code: "forbidden", message: LATER_MONTH });
    expect((await report(RECENT, "2026-11")).ok).toBe(true);
  });

  it("takes no purchase order file when downloads are off, though it still reads the plan and the orders", async () => {
    for (const format of ["csv", "xlsx", "sheets"]) {
      expect(await runPoExport({ db }, { apiKey: NO_FILES, format })).toMatchObject({ ok: false, code: "forbidden", message: DOWNLOADS_OFF });
    }
    expect(await runOrderExport({ db }, { apiKey: NO_FILES, orderId: ORDER_ID, format: "csv" })).toMatchObject({ ok: false, code: "forbidden", message: DOWNLOADS_OFF });
    expect((await loadPlan({ db }, { apiKey: NO_FILES })).ok).toBe(true);
    expect((await loadOrders({ db }, { apiKey: NO_FILES })).ok).toBe(true);
  });

  it("is refused everywhere once its last day has passed", async () => {
    const refused = { ok: false, code: "unauthorized" };
    expect(await report(EXPIRED)).toMatchObject(refused);
    expect(await loadPlan({ db }, { apiKey: EXPIRED })).toMatchObject(refused);
    expect(await loadOrders({ db }, { apiKey: EXPIRED })).toMatchObject(refused);
    expect(await createOrder({ db }, { apiKey: EXPIRED, supplier: "Acme Goods", seen: "x" })).toMatchObject(refused);
    expect(await authorizePortal(db, "alpha", EXPIRED)).toMatchObject({ ok: false, status: 401 });
  });

  it("carries its limits into the portal", async () => {
    expect(await authorizePortal(db, "alpha", NO_FILES)).toMatchObject({ ok: true, principal: { downloads: false, reportsFrom: null } });
    expect(await authorizePortal(db, "alpha", RECENT)).toMatchObject({ ok: true, principal: { downloads: true, reportsFrom: "2026-11" } });
  });
});

describe("the plan workbook the backend refuses", () => {
  const ask = (detail: string) =>
    downloadWorkbook({ fetchImpl: vi.fn(async () => new Response(JSON.stringify({ detail }), { status: 403 })) as unknown as typeof fetch }, { apiKey: "aah_some_key_0001" });

  it("is said in the backend's own sentence, and a refused role in the usual words", async () => {
    expect(await ask(DOWNLOADS_OFF)).toMatchObject({ ok: false, code: "forbidden", message: DOWNLOADS_OFF });
    expect(await ask("role collector may not read:inventory")).toMatchObject({ ok: false, message: "This key cannot read inventory." });
  });
});

describe("a key's last day", () => {
  // Friday 1 January 2027, 20:07 in Los Angeles, which is already the 2nd in UTC
  const evening = new Date("2027-01-02T04:07:00Z");

  it("is judged by the day it is where it was chosen", () => {
    expect(expired("2027-01-01", evening, "America/Los_Angeles")).toBe(false);
    expect(expired("2027-01-01", evening, "Asia/Manila")).toBe(true);
    expect(expired("2027-01-02", evening, "Asia/Manila")).toBe(false);
  });

  it("is judged in UTC for a key made without a zone, or with one nobody knows", () => {
    expect(expired("2027-01-01", evening)).toBe(true);
    expect(expired("2027-01-01", evening, "Not/AZone")).toBe(true);
    expect(expired(null, evening, "Asia/Manila")).toBe(false);
  });
});
