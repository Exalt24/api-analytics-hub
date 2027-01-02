import { afterAll, beforeAll, describe, expect, inject, it } from "vitest";
import { MockLanguageModelV4 } from "ai/test";
import pg from "pg";
import { runExport, type ExportFile, type ExportFailure } from "@/lib/report/export";
import { exportRequestSchema } from "@/lib/report/input";
import { createDb, pgDialect, type Db } from "@/lib/server/db";
import { CONN_A1, KEY_A, KEY_A_REVOKED, KEY_B, TENANT_A, TENANT_B, sha256 } from "./fixtures";
import { readCsv, readPdf, readXlsx } from "./readback";

const adminDsn = inject("adminDsn");
const run = describe.skipIf(!adminDsn);

function fakeModel(replies: object[]) {
  let call = 0;
  return new MockLanguageModelV4({
    doGenerate: async () => {
      const reply = replies[Math.min(call, replies.length - 1)];
      call += 1;
      return {
        content: [{ type: "text" as const, text: JSON.stringify(reply) }],
        finishReason: { unified: "stop" as const, raw: undefined },
        usage: {
          inputTokens: { total: 1, noCache: 1, cacheRead: undefined, cacheWrite: undefined },
          outputTokens: { total: 1, text: 1, reasoning: undefined },
        },
        warnings: [],
      };
    },
  });
}

const NOW = () => new Date("2026-11-09T00:00:00Z");
const base = { month: "2026-10", includeSummary: false } as const;

function ok(r: ExportFile | ExportFailure): ExportFile {
  if (!r.ok) throw new Error(`expected a file, got ${r.code}: ${r.message}`);
  return r;
}
function fail(r: ExportFile | ExportFailure): ExportFailure {
  if (r.ok) throw new Error("expected a failure, got a file");
  return r;
}

run("exporting a tenant's month through the real database layer", () => {
  let db: Db;
  beforeAll(() => {
    db = createDb(pgDialect(adminDsn, 4));
  });
  afterAll(async () => {
    await db.destroy();
  });
  const deps = (model: ReturnType<typeof fakeModel> | null = null) => ({ db, model, now: NOW });

  it("csv: tenant A's October, read back, equals the fixture rows and the hand-worked totals", async () => {
    const file = ok(await runExport(deps(), { ...base, apiKey: KEY_A, format: "csv" }));
    expect(file.filename).toBe("report-alpha-2026-10.csv");
    expect(file.mimeType).toBe("text/csv; charset=utf-8");
    expect(readCsv(file.bytes)).toEqual([
      ["date", "orders", "gross_sales", "refunds", "average_order_value", "currency"],
      ["2026-10-01", "15", "1234.56", "10.00", "82.30", "USD"],
      ["2026-10-02", "8", "987.65", "0.00", "123.46", "USD"], // 987.65 over 8 is 123.456
      ["2026-10-03", "15", "1500.00", "25.50", "100.00", "USD"],
      ["total", "38", "3722.21", "35.50", "97.95", "USD"],
    ]);
  });

  it("xlsx: the workbook holds the same figures as numbers", async () => {
    const file = ok(await runExport(deps(), { ...base, apiKey: KEY_A, format: "xlsx" }));
    expect(file.mimeType).toBe("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet");
    expect(file.bytes.subarray(0, 2).toString("latin1")).toBe("PK"); // a zip, as an .xlsx is
    const { sheets } = await readXlsx(file.bytes);
    expect(sheets.Totals).toEqual([
      ["Metric key", "Metric", "Total", "Currency", "Days with data"],
      ["gross_sales", "Gross sales", 3722.21, "USD", 3],
      ["orders", "Orders", 38, "", 3],
      ["refunds", "Refunds", 35.5, "USD", 3],
      // a row with no days of its own: it is worked out from the two above
      ["average_order_value", "Avg order value", 97.95, "USD"],
    ]);
    expect(sheets.Daily).toEqual([
      ["Date", "Orders", "Gross sales (USD)", "Refunds (USD)", "Avg order value (USD)"],
      ["2026-10-01", 15, 1234.56, 10, 82.3],
      ["2026-10-02", 8, 987.65, 0, 123.46],
      ["2026-10-03", 15, 1500, 25.5, 100],
      ["Total", 38, 3722.21, 35.5, 97.95],
    ]);
  });

  it("pdf: a figure from an account not read for the month before is not compared, and the file says so", async () => {
    const admin = new pg.Client({ connectionString: adminDsn });
    await admin.connect();
    await admin.query("insert into metric_snapshot (tenant_id, connection_id, metric_key, observed_on, value_numeric, currency) values ($1, $2, 'orders', '2026-08-31', 1, null)", [TENANT_A, CONN_A1]);
    // the second account read only from October, as one connected that month is
    const run = await admin.query("update sync_run set window_start = '2026-10-01' where tenant_id = $1 returning id", [TENANT_A]);
    try {
      const flat = (await readPdf(ok(await runExport(deps(), { ...base, apiKey: KEY_A, format: "pdf" })).bytes)).lines.join("\n");
      expect(flat).not.toContain("down 68%");
      expect(flat).toContain("No change is shown for Orders");
    } finally {
      await admin.query("delete from metric_snapshot where observed_on = '2026-08-31'");
      await admin.query("update sync_run set window_start = '2026-09-01' where id = $1", [run.rows[0].id]);
      await admin.end();
    }
  });

  it("pdf: the text extracted from the file has the tenant, the totals, the change on September and every day", async () => {
    // the figures otherwise begin part way through September: a day in August makes September a whole month to compare with
    const admin = new pg.Client({ connectionString: adminDsn });
    await admin.connect();
    await admin.query("insert into metric_snapshot (tenant_id, connection_id, metric_key, observed_on, value_numeric, currency) values ($1, $2, 'orders', '2026-08-31', 1, null)", [TENANT_A, CONN_A1]);
    const part = ok(await runExport(deps(), { ...base, apiKey: KEY_A, format: "pdf" }).finally(() => admin.query("delete from metric_snapshot where observed_on = '2026-08-31'")));
    const file = ok(await runExport(deps(), { ...base, apiKey: KEY_A, format: "pdf" }));
    await admin.end();
    // begun on 15 September, so only the days both months have are compared, and October has none of them
    expect((await readPdf(file.bytes)).lines.join("\n")).not.toContain("Change is against");
    const september = ok(await runExport(deps(), { ...base, month: "2026-09", apiKey: KEY_A, format: "pdf" }));
    expect((await readPdf(september.bytes)).lines.join("\n")).toContain("Part month: 15 to 30 September only: the stored figures begin on 15 September 2026.");
    // and a month before anything is stored is said as that, with no sync to run for it
    expect(fail(await runExport(deps(), { ...base, month: "2026-08", apiKey: KEY_A, format: "csv" })).message).toBe("No stored data for August 2026: the stored figures begin on 15 September 2026. Pick that month or a later one.");
    expect(part.bytes.subarray(0, 5).toString("latin1")).toBe("%PDF-");
    const pdf = await readPdf(part.bytes);
    const flat = pdf.lines.join("\n");
    expect(flat).toContain("Alpha Outfitters");
    expect(flat).toMatch(/Gross sales\s+\$3,722\.21\s+3 days/);
    expect(flat).toMatch(/Orders\s+38\s+3 days/);
    expect(flat).toMatch(/Refunds\s+\$35\.50\s+3 days/);
    expect(flat).toContain("Change is against September 2026.");
    expect(flat).toContain("Orders 38 3 days, down 68%");
    expect(flat).toContain("2026-10-01 15 $1,234.56 $10.00 $82.30");
    expect(flat).toContain("2026-10-03 15 $1,500.00 $25.50 $100.00");
  });

  it("never puts the other tenant's figures or name in any format", async () => {
    for (const format of ["csv", "xlsx", "pdf"] as const) {
      const file = ok(await runExport(deps(), { ...base, apiKey: KEY_A, format }));
      const text =
        format === "csv"
          ? file.bytes.toString("utf8")
          : format === "xlsx"
            ? JSON.stringify((await readXlsx(file.bytes)).sheets)
            : (await readPdf(file.bytes)).text;
      for (const leak of ["777", "555", "7770000", "77,700", "EUR", "Bravo"]) expect(text, `${format} ${leak}`).not.toContain(leak);
    }
    const b = ok(await runExport(deps(), { ...base, apiKey: KEY_B, format: "csv" }));
    expect(b.filename).toBe("report-bravo-2026-10.csv");
    expect(readCsv(b.bytes)).toContainEqual(["2026-10-01", "777", "77700.00", "100.00", "EUR"]);
    expect(b.bytes.toString("utf8")).not.toContain("123456");
  });

  it("holds a request that skips the form to the same Zod rules: nothing reaches the database", async () => {
    const bad: Array<[string, unknown, string]> = [
      ["month 13", { ...base, apiKey: KEY_A, format: "csv", month: "2026-13" }, "month"],
      ["month 1", { ...base, apiKey: KEY_A, format: "csv", month: "2026-1" }, "month"],
      ["sql in month", { ...base, apiKey: KEY_A, format: "csv", month: "2026-10'; drop table tenant;--" }, "month"],
      ["unknown format", { ...base, apiKey: KEY_A, format: "docx" }, "format"],
      ["short key", { ...base, apiKey: "x", format: "csv" }, "apiKey"],
      ["summary as a string", { ...base, apiKey: KEY_A, format: "csv", includeSummary: "yes" }, "includeSummary"],
      ["no body", undefined, "request"],
      ["bad attachment key", { ...base, apiKey: KEY_A, format: "csv", attachment: { objectKey: "../../etc/passwd", filename: "x" } }, "attachment.objectKey"],
    ];
    for (const [name, body, field] of bad) {
      const r = fail(await runExport(deps(), body));
      expect(r.code, name).toBe("invalid_input");
      expect(Object.keys(r.fieldErrors ?? {}), name).toContain(field);
    }
  });

  it("refuses a month that has not started, an unknown key and a revoked key", async () => {
    expect(fail(await runExport(deps(), { ...base, apiKey: KEY_A, format: "csv", month: "2026-12" })).code).toBe("invalid_input");
    expect(fail(await runExport(deps(), { ...base, apiKey: "aah_not_a_real_key_000000", format: "csv" })).code).toBe("unauthorized");
    expect(fail(await runExport(deps(), { ...base, apiKey: KEY_A_REVOKED, format: "csv" })).code).toBe("unauthorized");
  });

  it("says there is no data for a month with none, instead of sending an empty file", async () => {
    const r = fail(await runExport(deps(), { ...base, apiKey: KEY_A, format: "csv", month: "2026-08" }));
    expect(r.code).toBe("no_data");
    expect(r.message).toContain("August 2026");
  });

  it("holds each action to its own format", async () => {
    const r = fail(await runExport(deps(), { ...base, apiKey: KEY_A, format: "pdf" }, "csv"));
    expect(r.code).toBe("invalid_input");
    expect(Object.keys(r.fieldErrors ?? {})).toContain("format");
  });

  it("accepts a document under the tenant's own prefix and refuses one under another's", async () => {
    const own = `tenants/${TENANT_A}/reports/2026-10/11111111-1111-4111-8111-111111111111-source.pdf`;
    const file = ok(await runExport(deps(), { ...base, apiKey: KEY_A, format: "csv", attachment: { objectKey: own, filename: "source.pdf" } }));
    expect(readCsv(file.bytes)).toContainEqual(["source_document", "source.pdf", "", "", "", ""]);
    // the storage path holds the tenant id, so it is in no cell of the file
    expect(readCsv(file.bytes).flat().filter((cell) => cell.includes("tenants/"))).toEqual([]);
    const theirs = `tenants/${TENANT_B}/reports/2026-10/11111111-1111-4111-8111-111111111111-source.pdf`;
    const r = fail(await runExport(deps(), { ...base, apiKey: KEY_A, format: "csv", attachment: { objectKey: theirs, filename: "source.pdf" } }));
    expect(r.code).toBe("forbidden");
  });

  it("with the summary on and a clean model reply, the summary is in all three formats as AI-written", async () => {
    const reply = {
      headline: "October 2026 orders and sales",
      highlights: [{ metricKey: "orders", text: "Orders totalled 38 over 3 days." }],
    };
    for (const format of ["csv", "xlsx", "pdf"] as const) {
      const file = ok(await runExport(deps(fakeModel([reply])), { ...base, includeSummary: true, apiKey: KEY_A, format }));
      expect(file.summary?.source).toBe("ai");
      const text =
        format === "csv"
          ? JSON.stringify(readCsv(file.bytes))
          : format === "xlsx"
            ? JSON.stringify((await readXlsx(file.bytes)).sheets.Summary)
            : (await readPdf(file.bytes)).text;
      expect(text, format).toContain("Orders totalled 38 over 3 days.");
    }
  });

  it("with the summary on and a model that keeps inventing figures, every format says it used the template", async () => {
    const reply = { headline: "A great month", highlights: [{ metricKey: "orders", text: "Orders rose 31% to 52." }] };
    for (const format of ["csv", "xlsx", "pdf"] as const) {
      const file = ok(await runExport(deps(fakeModel([reply, reply])), { ...base, includeSummary: true, apiKey: KEY_A, format }));
      expect(file.summary?.source).toBe("template");
      const text =
        format === "csv"
          ? JSON.stringify(readCsv(file.bytes))
          : format === "xlsx"
            ? JSON.stringify((await readXlsx(file.bytes)).sheets.Summary)
            : (await readPdf(file.bytes)).text;
      expect(text, format).not.toContain("cited figures that are not in the data");
      expect(text, format).not.toContain("52");
    }
  });

  it("with no model key the export still works and says why there is no AI summary", async () => {
    const file = ok(await runExport(deps(null), { ...base, includeSummary: true, apiKey: KEY_A, format: "csv" }));
    expect(readCsv(file.bytes)).toContainEqual(["summary_source", "template", "", "", "", ""]);
  });
});

describe("the request schema", () => {
  it("accepts a well formed request and rejects the tenant id as an input", () => {
    const good = exportRequestSchema.safeParse({ apiKey: KEY_A, format: "xlsx", month: "2026-10", includeSummary: true });
    expect(good.success).toBe(true);
    // a tenant id in the body is ignored: the tenant comes from the key
    const withTenant = exportRequestSchema.safeParse({ apiKey: KEY_A, format: "xlsx", month: "2026-10", includeSummary: true, tenantId: TENANT_B });
    expect(withTenant.success && "tenantId" in withTenant.data).toBe(false);
  });
});

/** An account of its own, so that what these change is read by no other test file. */
run("an export of an account that stopped, began late or has no store", () => {
  const TENANT = "eeeeeeee-0000-4000-8000-0000000000ee";
  const SHOP = "e1e1e1e1-0000-4000-8000-0000000000e1";
  const LATE = "e2e2e2e2-0000-4000-8000-0000000000e2";
  const KEY = "aah_test_echo_viewer_key_0005";
  let db: Db;
  let admin: pg.Client;
  const deps = () => ({ db, model: null, now: NOW });
  const request = { ...base, apiKey: KEY } as const;

  const store = (id: string, account: string) =>
    admin.query("insert into platform_connection (id, tenant_id, platform, external_account, credentials_enc) values ($1, $2, 'shopify', $3, decode('00', 'hex'))", [id, TENANT, account]);
  const orders = (conn: string, day: string, value: number) =>
    admin.query("insert into metric_snapshot (tenant_id, connection_id, metric_key, observed_on, value_numeric, currency) values ($1, $2, 'orders', $3, $4, null)", [TENANT, conn, day, value]);
  const flatPdf = async (month: string) => (await readPdf(ok(await runExport(deps(), { ...request, month, format: "pdf" })).bytes)).lines.join(" ");

  beforeAll(async () => {
    db = createDb(pgDialect(adminDsn, 2));
    admin = new pg.Client({ connectionString: adminDsn });
    await admin.connect();
    await admin.query("delete from tenant where id = $1", [TENANT]);
    await admin.query("insert into tenant (id, slug, name) values ($1, 'echo', 'Echo Supply')", [TENANT]);
    await admin.query("insert into api_key (tenant_id, key_hash, label, role) values ($1, $2, 'test-echo', 'viewer')", [TENANT, sha256(KEY)]);
    await store(SHOP, "echo.invalid");
    for (const [day, value] of [["2026-08-31", 1], ["2026-09-01", 30], ["2026-10-01", 15], ["2026-10-02", 8], ["2026-10-03", 15]] as const) await orders(SHOP, day, value);
  });
  afterAll(async () => {
    await admin.query("delete from tenant where id = $1", [TENANT]);
    await admin.end();
    await db.destroy();
  });

  it("compares only the days a stopped store was read, and says so", async () => {
    await admin.query(
      "insert into sync_run (tenant_id, connection_id, trigger, window_start, window_end, status, finished_at) values ($1, $2, 'manual', '2026-08-01', '2026-10-02', 'succeeded', '2026-10-03 06:00+00')",
      [TENANT, SHOP],
    );
    const flat = await flatPdf("2026-10");
    expect(flat).toContain("Part month: 1 to 3 October, with 3 October not complete: the store has not been read in full after 2 October 2026.");
    expect(flat).toContain("Change is against 1 to 2 September.");
    // 23 orders on the two days read against 30: not the 38 of three days
    expect(flat).toContain("Orders 38 3 days, down 23% (23)");
    await admin.query("delete from sync_run where tenant_id = $1", [TENANT]);
  });

  it("says which figures an account read from part way through the month feeds", async () => {
    await store(LATE, "echo-two.invalid");
    await orders(LATE, "2026-10-12", 4);
    const said = "Orders is not whole before 12 October 2026: echo-two.invalid is read from that day.";
    expect(await flatPdf("2026-10")).toContain(said);
    expect(readCsv(ok(await runExport(deps(), { ...request, format: "csv" })).bytes).flat()).toContain(said);
  });

  it("names a store connected and never read, which the totals leave out", async () => {
    // the second store is the one the test above connected
    const said = "echo-two.invalid is connected but has not been read yet, so these figures do not include it.";
    await admin.query("delete from metric_snapshot where connection_id = $1", [LATE]);
    expect(await flatPdf("2026-10")).toContain(said);
    expect(readCsv(ok(await runExport(deps(), { ...request, format: "csv" })).bytes).flat()).toContain(said);
    await orders(LATE, "2026-10-12", 4);
    expect(await flatPdf("2026-10")).not.toContain("has not been read yet");
  });

  it("does not call a month part read because a disconnected store stops in it, and names that store", async () => {
    for (const [conn, upTo, at] of [[SHOP, "2026-10-31", "2026-11-01 06:00+00"], [LATE, "2026-10-12", "2026-10-13 06:00+00"]] as const) {
      await admin.query("insert into sync_run (tenant_id, connection_id, trigger, window_start, window_end, status, finished_at) values ($1, $2, 'manual', '2026-08-01', $3, 'succeeded', $4)", [TENANT, conn, upTo, at]);
    }
    await admin.query("update platform_connection set status = 'revoked' where id = $1", [LATE]);
    const flat = await flatPdf("2026-10");
    expect(flat).not.toContain("Part month");
    expect(flat).toContain("echo-two.invalid is disconnected, so its sales are here to 12 October 2026 only, and no change from the month before is shown.");
    expect(flat).not.toMatch(/(Up|Down) [0-9.]+%/);
    // one that sold nothing in either month holds nothing back
    await admin.query("update metric_snapshot set value_numeric = 0 where connection_id = $1", [LATE]);
    expect(await flatPdf("2026-10")).not.toContain("echo-two.invalid is disconnected");
    await admin.query("delete from sync_run where tenant_id = $1", [TENANT]);
  });

  it("says that no store is connected rather than to run a sync", async () => {
    await admin.query("update platform_connection set status = 'revoked' where tenant_id = $1", [TENANT]);
    const r = fail(await runExport(deps(), { ...request, format: "csv", month: "2026-07" }));
    expect(r.message).toBe("No store is connected to this account yet, so there is nothing stored for July 2026.");
  });
});

/** Two stores, the second read only from the 3rd of September: the totals of September do not hold it whole. */
run("a month a second store began a few days into", () => {
  const TENANT = "ffffffff-0000-4000-8000-0000000000ff";
  const MAIN = "f1f1f1f1-0000-4000-8000-0000000000f1";
  const SECOND = "f2f2f2f2-0000-4000-8000-0000000000f2";
  const AMAZON = "f3f3f3f3-0000-4000-8000-0000000000f3";
  const KEY = "aah_test_foxtrot_viewer_key_0006";
  let db: Db;
  let admin: pg.Client;
  const deps = () => ({ db, model: null, now: NOW });
  const flatPdf = async (month: string) => (await readPdf(ok(await runExport(deps(), { ...base, apiKey: KEY, month, format: "pdf" })).bytes)).lines.join(" ");
  const store = (id: string, platform: string, account: string, name: string) =>
    admin.query("insert into platform_connection (id, tenant_id, platform, external_account, display_name, credentials_enc) values ($1, $2, $3, $4, $5, decode('00', 'hex'))",
      [id, TENANT, platform, account, name]);
  const orders = (conn: string, month: string, from: number, to: number, value: number) =>
    admin.query(
      "insert into metric_snapshot (tenant_id, connection_id, metric_key, observed_on, value_numeric) select $1, $2, 'orders', $3::date + g, $4 from generate_series($5::int - 1, $6::int - 1) g",
      [TENANT, conn, `${month}-01`, value, from, to],
    );
  const read = (conn: string, from: string, to: string) =>
    admin.query(
      "insert into sync_run (tenant_id, connection_id, trigger, window_start, window_end, status, finished_at) values ($1, $2, 'manual', $3, $4::date, 'succeeded', $4::date + interval '30 hours')",
      [TENANT, conn, from, to],
    );

  beforeAll(async () => {
    db = createDb(pgDialect(adminDsn, 2));
    admin = new pg.Client({ connectionString: adminDsn });
    await admin.connect();
    await admin.query("delete from tenant where id = $1", [TENANT]);
    await admin.query("insert into tenant (id, slug, name) values ($1, 'foxtrot', 'Foxtrot Supply')", [TENANT]);
    await admin.query("insert into api_key (tenant_id, key_hash, label, role) values ($1, $2, 'test-foxtrot', 'viewer')", [TENANT, sha256(KEY)]);
    await store(MAIN, "shopify", "foxtrot.invalid", "Main shop");
    await store(SECOND, "shopify", "foxtrot-two.invalid", "R35 Shop");
    await orders(MAIN, "2026-08", 31, 31, 1);
    await orders(MAIN, "2026-09", 1, 30, 10);
    await orders(MAIN, "2026-10", 1, 31, 10);
    await orders(SECOND, "2026-09", 3, 30, 10);
    await orders(SECOND, "2026-10", 1, 31, 10);
    await read(MAIN, "2026-08-31", "2026-10-31");
    await read(SECOND, "2026-09-03", "2026-10-31");
  });
  afterAll(async () => {
    await admin.query("delete from tenant where id = $1", [TENANT]);
    await admin.end();
    await db.destroy();
  });

  it("compares the days both stores have, as the dashboard does, and names the store that began late", async () => {
    const flat = await flatPdf("2026-10");
    expect(flat).toContain("Change is against 3 to 30 September, when the figures of R35 Shop begin.");
    // 560 on the 28 days of each, not the 620 of October against the 580 of a September that is short two days of one store
    expect(flat).toContain("Orders 620 31 days, no change (560)");
  });

  it("says that the month it began in does not hold it whole, and names it", async () => {
    expect(await flatPdf("2026-09")).toContain("Orders is not whole before 3 September 2026: R35 Shop is read from that day.");
  });

  it("names the store that stopped being read", async () => {
    await admin.query("delete from sync_run where connection_id = $1", [SECOND]);
    await read(SECOND, "2026-09-03", "2026-10-20");
    try {
      expect(await flatPdf("2026-10")).toContain("R35 Shop has not been read in full after 20 October 2026");
    } finally {
      await admin.query("delete from sync_run where connection_id = $1", [SECOND]);
      await read(SECOND, "2026-09-03", "2026-10-31");
    }
  });

  it("counts an Amazon account as one of the stores, as the dashboard does", async () => {
    await store(AMAZON, "amazon_sp_api", "A1FOXTROT", "Amazon shelf");
    await orders(AMAZON, "2026-10", 1, 12, 1);
    await read(AMAZON, "2026-08-31", "2026-10-12");
    try {
      expect(await flatPdf("2026-10")).toContain("Amazon shelf has not been read in full after 12 October 2026");
    } finally {
      await admin.query("delete from platform_connection where id = $1", [AMAZON]);
    }
  });
});
