/**
 * The thirtieth review, in the report data: a key held to a later month is shown no change against the month before it, searches older than its
 * first month are left out, and a day read only in part is not said to be left out of totals that hold it.
 */
import pg from "pg";
import { afterAll, beforeAll, describe, expect, inject, it } from "vitest";
import { readPortalMonth, readPortalSearch } from "@/lib/portal";
import { partMonth } from "@/lib/report/data";
import { runExport } from "@/lib/report/export";
import { createDb, pgDialect, type Db } from "@/lib/server/db";
import { sha256 } from "./fixtures";

describe("a month whose last days were read only in part", () => {
  it("says so, and does not claim the totals stop before them", () => {
    expect(partMonth("2026-12", "2027-01-01", "2026-01-01", "2026-12-31", "2026-12-31")).toBe(
      "1 to 31 December, with 31 December not complete: the store has not been read in full after 30 December 2026",
    );
    expect(partMonth("2026-12", "2026-12-28", "2026-12-15", "2026-12-26", "2026-12-28")).toBe(
      "15 to 27 December only, with 26 to 27 December not complete: the stored figures begin on 15 December 2026, and the store has not been read in full after 25 December 2026",
    );
    expect(partMonth("2026-12", "2027-01-01", "2026-01-01", "2026-12-01", "2026-12-01")).toBe(
      "1 December, not complete: the store has not been read in full after 30 November 2026",
    );
  });

  it("still ends at the last day read when nothing is stored after it", () => {
    expect(partMonth("2026-12", "2027-01-01", "2026-01-01", "2026-12-21", "2026-12-20")).toBe("1 to 20 December only: the store has not been read in full after 20 December 2026");
  });
});

const adminDsn = inject("adminDsn");
const run = describe.skipIf(!adminDsn);

const FROM_OCTOBER = "aah_gap30_from_october_key_001";
// its own account, so the other files that share this database see none of these rows
const TENANT = "a9000000-0000-4000-8000-000000000030";

run("a key that sees reports from October", () => {
  let db: Db;
  let admin: pg.Client;
  beforeAll(async () => {
    db = createDb(pgDialect(adminDsn, 3));
    admin = new pg.Client({ connectionString: adminDsn });
    await admin.connect();
    await admin.query("delete from tenant where id = $1", [TENANT]);
    await admin.query("insert into tenant (id, slug, name) values ($1, 'gap30', 'Gap Thirty')", [TENANT]);
    await admin.query("insert into api_key (tenant_id, key_hash, label, role, reports_from) values ($1, $2, 'gap30', 'viewer', '2026-10')", [TENANT, sha256(FROM_OCTOBER)]);
    const { rows } = await admin.query("insert into platform_connection (tenant_id, platform, external_account, credentials_enc) values ($1, 'shopify', 'gap30.invalid', decode('00', 'hex')) returning id", [TENANT]);
    await admin.query(
      "insert into metric_snapshot (tenant_id, connection_id, metric_key, observed_on, value_numeric) select $1, $2, 'orders', day, 4 from generate_series('2026-09-01'::date, '2026-10-31'::date, '1 day') day",
      [TENANT, rows[0].id],
    );
  });
  afterAll(async () => {
    await admin.query("delete from tenant where id = $1", [TENANT]);
    await admin.end();
    await db.destroy();
  });

  it("is given no change against September on the portal or in a file", async () => {
    const full = await readPortalMonth(db, TENANT, "2026-10", "2026-11-09");
    expect(full.comparison?.previous.length, "the control: October has a September to compare with").toBeGreaterThan(0);
    const held = await readPortalMonth(db, TENANT, "2026-10", "2026-11-09", "2026-10");
    expect(held.comparison).toBeUndefined();
    const file = await runExport({ db, model: null, now: () => new Date("2026-11-09T00:00:00Z") }, { apiKey: FROM_OCTOBER, month: "2026-10", format: "pdf", includeSummary: false });
    expect(file.ok).toBe(true);
    if (!file.ok) return;
    const { extractText, getDocumentProxy } = await import("unpdf");
    const { text } = await extractText(await getDocumentProxy(new Uint8Array(file.bytes)), { mergePages: true });
    expect(text).toContain("Totals");
    expect(text).not.toContain("Change is against");
  });

  it("is shown no search from before its first month", async () => {
    const { rows } = await admin.query("insert into platform_connection (tenant_id, platform, external_account, credentials_enc) values ($1, 'gsc', 'sc-domain:gap30.invalid', decode('00', 'hex')) returning id", [TENANT]);
    await admin.query(
      "insert into search_top_row (tenant_id, connection_id, observed_on, dimension, key, clicks, impressions, position_milli) values ($1, $2, date_trunc('month', current_date)::date - 1, 'query', 'gap30 old search', 900, 900, 1000)",
      [TENANT, rows[0].id],
    );
    const all = await readPortalSearch(db, TENANT);
    expect(all.top.map((r) => r.query)).toContain("gap30 old search");
    const thisMonth = new Date().toISOString().slice(0, 7);
    const held = await readPortalSearch(db, TENANT, "", thisMonth);
    expect(held.top.map((r) => r.query)).not.toContain("gap30 old search");
  });
});
