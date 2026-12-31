// OBSERVE-OK: a Playwright test; every action is followed by an assertion on what the page shows or what the download holds, and each test ends with a screenshot.
/**
 * Drives the built dashboard in Chromium: open Reports, export a month as CSV, Excel and PDF,
 * and read each downloaded file back (parse the CSV, open the workbook, extract the PDF text)
 * to check it holds the stored figures. The expected figures are literals worked out by hand
 * from tests/fixtures.ts, so the test does not ask the code to say what the answer is.
 */
import { readFileSync } from "node:fs";
import { GetObjectCommand, ListObjectsV2Command } from "@aws-sdk/client-s3";
import { expect, test, type Download, type Page } from "@playwright/test";
import { makeS3Client } from "../lib/s3/presign";
import { KEY_A, KEY_B } from "../tests/fixtures";
import { readCsv, readPdf, readXlsx } from "../tests/readback";

const MODEL = "http://127.0.0.1:4010";

async function openReports(page: Page, key: string | undefined, said = "Signed in with an API key."): Promise<void> {
  await page.goto("/");
  await page.getByRole("link", { name: "Reports" }).click();
  await expect(page.getByRole("heading", { name: "Reports" })).toBeVisible();
  if (key !== undefined) {
    await page.getByLabel("API key").fill(key);
    await page.getByRole("button", { name: "Use key" }).click();
    await expect(page.getByText(said)).toBeVisible();
  }
  await expect(page.getByRole("button", { name: "Export report" })).toBeEnabled();
}

async function chooseFormat(page: Page, label: "CSV" | "Excel (.xlsx)" | "PDF"): Promise<void> {
  await page.getByRole("combobox", { name: "Format" }).click();
  await page.getByRole("option", { name: label }).click();
  await expect(page.getByRole("combobox", { name: "Format" })).toContainText(label);
}

async function exportAndRead(page: Page): Promise<{ download: Download; bytes: Buffer }> {
  const [download] = await Promise.all([page.waitForEvent("download"), page.getByRole("button", { name: "Export report" }).click()]);
  const path = await download.path();
  return { download, bytes: readFileSync(path) };
}

/** Tenant A's October as the CSV lays it out: one row a day, the average order value beside the figures, then the totals. */
const CSV_A = [
  ["date", "orders", "gross_sales", "refunds", "average_order_value", "currency"],
  ["2026-10-01", "15", "1234.56", "10.00", "82.30", "USD"],
  ["2026-10-02", "8", "987.65", "0.00", "123.46", "USD"],
  ["2026-10-03", "15", "1500.00", "25.50", "100.00", "USD"],
  ["total", "38", "3722.21", "35.50", "97.95", "USD"],
];
const DAYS_A = [
  "2026-10-01 15 $1,234.56 $10.00 $82.30",
  "2026-10-02 8 $987.65 $0.00 $123.46",
  "2026-10-03 15 $1,500.00 $25.50 $100.00",
];

test.describe("Reports page on the built dashboard", () => {
  test.beforeEach(async ({ request }) => {
    await request.delete(`${MODEL}/__log`);
  });

  test.afterEach(async ({ page }, testInfo) => {
    await page.screenshot({ path: testInfo.outputPath("final.png"), fullPage: true });
  });

  test("the dashboard links to Reports, and an export with no key says to add one", async ({ page }) => {
    await openReports(page, undefined);
    await page.getByRole("button", { name: "Export report" }).click();
    await expect(page.getByRole("alert").filter({ hasText: "Add your key above first." })).toBeVisible();
  });

  test("the Format menu stays on screen when the page is scrolled by its bar just after an export", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 480 });
    await openReports(page, KEY_A);
    await page.getByRole("textbox", { name: "Month" }).fill("2026-10");
    await exportAndRead(page);
    // a dragged scroll bar moves the page and sends no wheel, touch or key
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.getByRole("combobox", { name: "Format" }).click();
    await expect(page.getByRole("listbox")).toBeVisible();
    // two frames: anything that would pull the page does so as the menu is drawn
    await page.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))));
    await expect(page.getByRole("combobox", { name: "Format", includeHidden: true })).toBeInViewport({ ratio: 1 });
    await expect(page.getByRole("listbox")).toBeInViewport({ ratio: 1 });
  });

  test("CSV: the downloaded file holds tenant A's October, row for row", async ({ page }) => {
    await openReports(page, KEY_A);
    await page.getByLabel("Month", { exact: true }).fill("2026-10");
    const { download, bytes } = await exportAndRead(page);
    expect(download.suggestedFilename()).toBe("report-alpha-2026-10.csv");
    expect(readCsv(bytes)).toEqual(CSV_A);
    await expect(page.getByRole("main").getByText("Saved report-alpha-2026-10.csv")).toBeVisible();
  });

  test("Excel: the downloaded workbook holds the same figures as numbers", async ({ page }) => {
    await openReports(page, KEY_A);
    await page.getByLabel("Month", { exact: true }).fill("2026-10");
    await chooseFormat(page, "Excel (.xlsx)");
    const { download, bytes } = await exportAndRead(page);
    expect(download.suggestedFilename()).toBe("report-alpha-2026-10.xlsx");
    const { sheets } = await readXlsx(bytes);
    expect(sheets.Totals).toEqual([
      ["Metric key", "Metric", "Total", "Currency", "Days with data"],
      ["gross_sales", "Gross sales", 3722.21, "USD", 3],
      ["orders", "Orders", 38, "", 3],
      ["refunds", "Refunds", 35.5, "USD", 3],
      // a row with no days of its own: it is worked out from the two above
      ["average_order_value", "Avg order value", 97.95, "USD"],
    ]);
    // the same columns as the CSV: one row for each day, then the month's own row
    expect(sheets.Daily?.map((r) => r.map(String))).toEqual([
      ["Date", "Orders", "Gross sales (USD)", "Refunds (USD)", "Avg order value (USD)"],
      ["2026-10-01", "15", "1234.56", "10", "82.3"],
      ["2026-10-02", "8", "987.65", "0", "123.46"],
      ["2026-10-03", "15", "1500", "25.5", "100"],
      ["Total", "38", "3722.21", "35.5", "97.95"],
    ]);
  });

  test("PDF: the text extracted from the downloaded file holds the tenant, totals and every day", async ({ page }) => {
    await openReports(page, KEY_A);
    await page.getByLabel("Month", { exact: true }).fill("2026-10");
    await chooseFormat(page, "PDF");
    const { download, bytes } = await exportAndRead(page);
    expect(download.suggestedFilename()).toBe("report-alpha-2026-10.pdf");
    const pdf = await readPdf(bytes);
    const flat = pdf.lines.join("\n");
    expect(flat).toContain("Alpha Outfitters");
    expect(flat).toContain("October 2026");
    expect(flat).toMatch(/Gross sales\s+\$3,722\.21\s+3 days/);
    expect(flat).toMatch(/Orders\s+38\s+3 days/);
    expect(flat).toMatch(/Refunds\s+\$35\.50\s+3 days/);
    expect(flat).toContain("Avg order value $97.95");
    for (const day of DAYS_A) expect(flat).toContain(day);
  });

  test("another tenant's key gets its own figures and none of tenant A's", async ({ page }) => {
    await openReports(page, KEY_B);
    await page.getByLabel("Month", { exact: true }).fill("2026-10");
    const { bytes } = await exportAndRead(page);
    const text = bytes.toString("utf8");
    expect(readCsv(bytes)).toContainEqual(["2026-10-01", "777", "77700.00", "100.00", "EUR"]);
    expect(readCsv(bytes)).toContainEqual(["total", "1332", "77700.00", "58.33", "EUR"]);
    for (const leak of ["123456", "1234.56", "Alpha", "USD"]) expect(text).not.toContain(leak);
  });

  test("AI summary on: the model is called with the data and its checked summary is in the file", async ({ page, request }) => {
    await openReports(page, KEY_A);
    await page.getByLabel("Month", { exact: true }).fill("2026-10");
    await page.getByRole("switch", { name: "Include AI summary" }).click();
    const { bytes } = await exportAndRead(page);
    const rows = readCsv(bytes);
    expect(rows).toContainEqual(["summary_source", "ai", "", "", "", ""]);
    expect(rows).toContainEqual(["summary", "Orders totalled 38 over 3 days.", "", "", "", ""]);
    expect(rows).toContainEqual(["summary", "Gross sales totalled $3,722.21 over 3 days.", "", "", "", ""]);
    await expect(page.getByText("Summary written by the model. Every figure matched the data.")).toBeVisible();
    const log = (await (await request.get(`${MODEL}/__log`)).json()) as Array<{ month: string; prompt: string }>;
    expect(log.length).toBe(1);
    expect(log[0]?.prompt).toContain("metricKey orders | Orders | total 38 | days with data 3");
    expect(log[0]?.prompt).not.toContain("Alpha"); // the tenant name is not sent to the model
  });

  test("AI summary on, and a model that invents a figure twice: the file says it fell back to the template", async ({ page, request }) => {
    await openReports(page, KEY_A);
    await page.getByLabel("Month", { exact: true }).fill("2026-09");
    await page.getByRole("switch", { name: "Include AI summary" }).click();
    await chooseFormat(page, "PDF");
    const { bytes } = await exportAndRead(page);
    const pdf = await readPdf(bytes);
    const flat = pdf.lines.join("\n");
    expect(flat).not.toContain("Source:");
    expect(flat).not.toContain("cited figures that are not in the data");
    expect(flat).not.toContain("40%");
    expect(flat).not.toContain("61");
    expect(flat).toMatch(/Orders totalled 120 over 2 days with data\./);
    await expect(page.getByText(/Summary from a plain template\./)).toBeVisible();
    const log = (await (await request.get(`${MODEL}/__log`)).json()) as unknown[];
    expect(log.length).toBe(2); // the first try and the one retry, no more
  });

  test("an unknown key, and a month with no data, each show an error and no download", async ({ page }) => {
    await openReports(page, "aah_not_a_real_key_000000", "The saved API key was not accepted.");
    await page.getByLabel("Month", { exact: true }).fill("2026-10");
    await page.getByRole("button", { name: "Export report" }).click();
    await expect(page.getByRole("alert").filter({ hasText: "invalid API key" })).toBeVisible();

    await page.getByRole("button", { name: "sign out" }).click();
    await page.getByLabel("API key").fill(KEY_A);
    await page.getByRole("button", { name: "Use key" }).click();
    await page.getByLabel("Month", { exact: true }).fill("2025-01");
    await page.getByRole("button", { name: "Export report" }).click();
    await expect(page.getByRole("alert").filter({ hasText: "No stored data for January 2025" })).toBeVisible();
  });

  test("an export that is stopped does not hold the next one back", async ({ page }) => {
    await openReports(page, KEY_A);
    await page.getByLabel("Month", { exact: true }).fill("2026-10");
    let sent = 0;
    // the first is never answered
    await page.route("**/api/calls/exportCsv", async (route) => {
      sent += 1;
      if (sent > 1) await route.continue();
    });
    await page.getByRole("button", { name: "Export report" }).click();
    await expect.poll(() => sent).toBe(1);
    await page.getByRole("button", { name: "Stop" }).click();
    const { bytes } = await exportAndRead(page);
    expect(sent).toBe(2);
    expect(readCsv(bytes)).toContainEqual(CSV_A[1]);
  });

  test("the export button shows a working state until the server answers", async ({ page }) => {
    await openReports(page, KEY_A);
    await page.getByLabel("Month", { exact: true }).fill("2026-10");
    // hold the export's request until the test has looked at the page, then let it through
    let release: () => void = () => undefined;
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    await page.route("**/api/calls/exportCsv", async (route) => {
      await held;
      await route.continue();
    });
    const downloadDone = page.waitForEvent("download");
    await page.getByRole("button", { name: "Export report" }).click();
    await expect(page.getByRole("button", { name: "Exporting" })).toBeDisabled();
    await expect(page.getByRole("combobox", { name: "Format" })).toBeDisabled();
    release();
    await downloadDone;
    await expect(page.getByRole("button", { name: "Export report" })).toBeEnabled();
  });

  test("a document attached through a presigned URL is stored in S3 and named in the export", async ({ page }) => {
    test.skip(!process.env.E2E_S3_UP, "the S3 stand-in is not running (docker compose --profile s3 up -d --wait s3)");
    await openReports(page, KEY_A);
    await page.getByLabel("Month", { exact: true }).fill("2026-10");
    const content = Buffer.from("date,amount\n2026-10-01,1234.56\n", "utf8");
    await page.getByLabel("Source document").setInputFiles({ name: "bank statement.csv", mimeType: "text/csv", buffer: content });
    await expect(page.getByRole("main").getByText("Attached bank statement.csv.")).toBeVisible();
    const { bytes } = await exportAndRead(page);
    const rows = readCsv(bytes);
    expect(rows.find((r) => r[0] === "source_document")?.[1]).toBe("bank statement.csv");
    expect(rows.flat().filter((cell) => cell.includes("tenants/")), "the storage path is in no cell").toEqual([]);
    const client = makeS3Client({
      bucket: "report-documents",
      region: "us-east-1",
      endpoint: process.env.S3_TEST_ENDPOINT ?? "http://127.0.0.1:8333",
      accessKeyId: "webtestaccesskey",
      secretAccessKey: "webtest-secret-key-not-real",
    });
    // the file does not name the object, so it is found where the tenant's uploads go; the newest is this run's
    const listed = await client.send(new ListObjectsV2Command({ Bucket: "report-documents", Prefix: "tenants/aaaaaaaa-0000-4000-8000-00000000000a/reports/2026-10/" }));
    const newest = (listed.Contents ?? []).filter((o) => o.Key?.endsWith("-bank_statement.csv")).sort((a, b) => Number(b.LastModified) - Number(a.LastModified))[0];
    expect(newest?.Key).toMatch(/\/[0-9a-f-]{36}-bank_statement\.csv$/);
    const stored = await client.send(new GetObjectCommand({ Bucket: "report-documents", Key: newest?.Key }));
    expect(Buffer.from(await stored.Body!.transformToByteArray()).equals(content)).toBe(true);
  });
});
