import { PDFDocument } from "pdf-lib";
import { describe, expect, it } from "vitest";
import { buildCsv, csvCell } from "@/lib/report/csv";
import { compareMonths, computeTotals, lateWords, partMonth, readThroughDay, foldDaily, type DailyRow, type ReportData } from "@/lib/report/data";
import { displayAmount, monthBounds, monthName, namedDollar, plainAmount } from "@/lib/report/format";
import { buildPdf, pdfSafe } from "@/lib/report/pdf";
import { buildXlsx } from "@/lib/report/xlsx";
import { readCsv, readPdf, readXlsx } from "./readback";
import { sampleData } from "./report-data";

describe("a bare dollar sign beside another currency", () => {
  const usd = { unit: "minor_currency", currency: "USD" } as const;
  const aud = { unit: "minor_currency", currency: "AUD" } as const;
  const count = { unit: "count", currency: null } as const;

  it("is named only when the report holds another currency", () => {
    expect(namedDollar("Sales", usd, [usd, aud])).toBe("Sales (USD)");
    expect(namedDollar("Sales", usd, [usd, count])).toBe("Sales");
    expect(namedDollar("Gross sales", aud, [usd, aud])).toBe("Gross sales");
    expect(namedDollar("Orders", count, [usd, aud])).toBe("Orders");
  });
});

describe("money in integers", () => {
  it("formats minor units without a float", () => {
    expect(plainAmount(123456n, "minor_currency", "USD")).toBe("1234.56");
    expect(plainAmount(5n, "minor_currency", "USD")).toBe("0.05");
    expect(plainAmount(0n, "minor_currency", "USD")).toBe("0.00");
    expect(plainAmount(-1999n, "minor_currency", "USD")).toBe("-19.99");
    expect(plainAmount(12345n, "minor_currency", "JPY")).toBe("12345"); // no minor unit
    expect(plainAmount(38n, "count", null)).toBe("38");
  });

  it("is exact past 2^53, where a float is not", () => {
    const big = 9007199254740993n; // 2^53 + 1
    expect(plainAmount(big, "minor_currency", "USD")).toBe("90071992547409.93");
    expect(String(Number(big))).not.toBe("9007199254740993"); // the float would have lost the last digit
  });

  it("groups the reader form and prefixes the currency", () => {
    expect(displayAmount(372221n, "minor_currency", "USD")).toBe("$3,722.21");
    expect(displayAmount(123456789n, "minor_currency", "EUR")).toBe("EUR 1,234,567.89");
    expect(displayAmount(-250000n, "minor_currency", "USD")).toBe("-$2,500.00");
    expect(displayAmount(1234567n, "count", null)).toBe("1,234,567");
  });

  it("names months and bounds them, December into January included", () => {
    expect(monthName("2026-10")).toBe("October 2026");
    expect(monthBounds("2026-10")).toEqual({ start: "2026-10-01", end: "2026-11-01" });
    expect(monthBounds("2026-12")).toEqual({ start: "2026-12-01", end: "2027-01-01" });
    expect(() => monthBounds("2026-13")).toThrow();
    expect(() => monthBounds("2026-1")).toThrow();
  });
});

describe("csv cells", () => {
  it("quotes a comma, a double quote and a line break, and doubles the quote", () => {
    expect(csvCell("plain")).toBe("plain");
    expect(csvCell("a,b")).toBe('"a,b"');
    expect(csvCell('say "hi"')).toBe('"say ""hi"""');
    expect(csvCell("two\nlines")).toBe('"two\nlines"');
  });

  it("defuses a text cell a spreadsheet would run as a formula, but not a signed number", () => {
    for (const evil of ["=SUM(A1:A9)", "+1+1", "-2+3", "@cmd", "\tcmd"]) expect(csvCell(evil).replace(/^"/, "").startsWith("'")).toBe(true);
    expect(csvCell("-19.99", true)).toBe("-19.99");
  });

  it("round trips a hostile file name through a CSV parser", () => {
    const filename = '=HYPERLINK("http://x","y"),"q".pdf';
    const parsed = readCsv(buildCsv(sampleData({ attachment: { filename, objectKey: "tenants/x/a.pdf" } })));
    expect(parsed.at(-1)?.slice(0, 2)).toEqual(["source_document", `'${filename}`]);
  });
});

describe("the three formats hold the same data", () => {
  const data = sampleData();

  it("csv: one row for each day, one column for each figure and the average order value, then the totals", () => {
    expect(readCsv(buildCsv(data))).toEqual([
      ["date", "orders", "gross_sales", "refunds", "average_order_value", "currency"],
      ["2026-10-01", "15", "1234.56", "10.00", "82.30", "USD"],
      ["2026-10-02", "8", "987.65", "", "123.46", "USD"],
      ["2026-10-03", "15", "1500.00", "25.50", "100.00", "USD"],
      ["total", "38", "3722.21", "35.50", "97.95", "USD"],
    ]);
  });

  it("csv: money held in two currencies gets a column for each, and no average across them", () => {
    const daily = foldDaily([
      { date: "2026-10-01", metricKey: "orders", label: "Orders", unit: "count", currency: null, value: 2n },
      { date: "2026-10-01", metricKey: "gross_sales", label: "Gross sales", unit: "minor_currency", currency: "USD", value: 100n },
      { date: "2026-10-01", metricKey: "gross_sales", label: "Gross sales", unit: "minor_currency", currency: "PHP", value: 900n },
    ]);
    expect(readCsv(buildCsv({ ...data, daily, totals: computeTotals(daily) }))).toEqual([
      ["date", "orders", "gross_sales_PHP", "gross_sales_USD", "currency"],
      ["2026-10-01", "2", "9.00", "1.00", ""],
      ["total", "2", "9.00", "1.00", ""],
    ]);
  });

  it("xlsx: three sheets, numbers as numbers, money with two decimals shown", async () => {
    const { sheets, formats } = await readXlsx(await buildXlsx(data));
    expect(Object.keys(sheets)).toEqual(["Summary", "Totals", "Daily"]);
    expect(sheets.Totals).toEqual([
      ["Metric key", "Metric", "Total", "Currency", "Days with data"],
      ["gross_sales", "Gross sales", 3722.21, "USD", 3],
      ["orders", "Orders", 38, "", 3],
      ["refunds", "Refunds", 35.5, "USD", 2],
      // a row with no days of its own: it is worked out from the two above
      ["average_order_value", "Avg order value", 97.95, "USD"],
    ]);
    // the same columns as the CSV: one row for each day, then the month's own row
    expect(sheets.Daily?.[0]).toEqual(["Date", "Orders", "Gross sales (USD)", "Refunds (USD)", "Avg order value (USD)"]);
    expect(sheets.Daily?.[1]).toEqual(["2026-10-01", 15, 1234.56, 10, 82.3]);
    expect(sheets.Daily?.at(-1)).toEqual(["Total", 38, 3722.21, 35.5, 97.95]);
    expect(sheets.Daily?.length).toBe(5);
    expect(formats.Totals).toContain("#,##0.00");
  });

  it("pdf: the title, every total, the average order value, a chart and one row for each day come back as text", async () => {
    const pdf = await readPdf(await buildPdf(data));
    expect(pdf.text).toContain("Alpha Outfitters");
    expect(pdf.text).toContain("October 2026");
    const flat = pdf.lines.join("\n");
    expect(flat).toMatch(/Gross sales\s+\$3,722\.21\s+3 days/);
    expect(flat).toMatch(/Orders\s+38\s+3 days/);
    expect(flat).toMatch(/Refunds\s+\$35\.50\s+2 days/);
    expect(flat).toMatch(/Avg order value\s+\$97\.95/);
    expect(flat).toContain("Gross sales by day");
    expect(flat).toContain("2026-10-01 15 $1,234.56 $10.00 $82.30");
    expect(flat).toContain("2026-10-02 8 $987.65 - $123.46");
    expect(flat).toContain("Total 38 $3,722.21 $35.50 $97.95");
  });

  it("pdf: with no summary asked for, it says nothing about one", async () => {
    const pdf = await readPdf(await buildPdf(data));
    expect(pdf.text).not.toContain("Summary");
  });

  it("pdf: the month before is compared, over the full days of a month still running", async () => {
    const earlier = data.daily.map((r) => ({ ...r, date: r.date.replace("2026-10", "2026-09"), value: r.value / 2n }));
    const whole = compareMonths("2026-10", data.daily, earlier, "2026-11-05");
    expect(whole?.against).toBe("September 2026");
    const running = compareMonths("2026-10", data.daily, earlier, "2026-10-03");
    expect(running?.against).toBe("the first 2 days of September 2026");
    expect(running?.current.find((t) => t.metricKey === "orders")?.total).toBe(23n);
    expect(compareMonths("2026-10", data.daily, [], "2026-11-05")).toBeUndefined();
    const flat = (await readPdf(await buildPdf({ ...data, comparison: whole }))).lines.join("\n");
    expect(flat).toContain("Change is against September 2026.");
    expect(flat).toMatch(/Orders\s+38\s+3 days, up 111%/);
    expect(flat).toMatch(/Avg order value\s+\$97\.95\s+down \d+%/);
  });

  it("pdf: a month of 31 days, its chart and its total stay on one page", async () => {
    const daily = Array.from({ length: 31 }, (_, i) => ({ ...data.daily[0], date: `2026-10-${String(i + 1).padStart(2, "0")}` }));
    const doc = await PDFDocument.load(await buildPdf({ ...data, daily }));
    expect(doc.getPageCount()).toBe(1);
  });

  it("pdf: a long summary headline wraps onto several lines instead of running off the page", async () => {
    const headline = "October 2026 recorded total gross sales of 24192.00 USD, net sales of 23967.00 USD, 536 orders, and refunds totaling 225.00 USD across the month for this client";
    const pdf = await readPdf(await buildPdf(data, { source: "ai", headline, highlights: [] }));
    const parts = pdf.lines.filter((l) => /October 2026 recorded|net sales of|refunds totaling|across the month/.test(l));
    expect(parts.length).toBeGreaterThan(1);
    expect(Math.max(...parts.map((l) => l.length))).toBeLessThan(headline.length);
    expect(pdf.lines.join(" ")).toContain("across the month for this client");
  });

  it("pdf: a long tenant name in the title wraps instead of running off the page", async () => {
    const name = "The Very Long Named Regional Outfitters and Adventure Equipment Supply Company of the Northern Highlands";
    const pdf = await readPdf(await buildPdf({ ...data, tenantName: name }));
    const title = pdf.lines.slice(0, pdf.lines.findIndex((l) => l.startsWith("Monthly report")));
    expect(title.length).toBeGreaterThan(1);
    expect(title.join(" ")).toBe(name);
  });

  it("pdf: a long source document name with no spaces is cut into lines that fit the page", async () => {
    const filename = `${"quarterly-board-pack-final-".repeat(7)}v2.pdf`;
    const pdf = await readPdf(await buildPdf({ ...data, attachment: { filename, objectKey: "tenants/x/reports/2026-10/source.pdf" } }));
    const after = pdf.lines.slice(pdf.lines.indexOf("Source document") + 1);
    expect(after.length).toBeGreaterThan(1);
    expect(Math.max(...after.map((l) => l.length))).toBeLessThan(filename.length);
    expect(after.join("")).toBe(filename);
  });

  it("pdf: more figures than fit side by side go in further tables, onto more pages, to the last row", async () => {
    const rows: DailyRow[] = [];
    for (let d = 1; d <= 28; d += 1) {
      for (let k = 1; k <= 12; k += 1) {
        rows.push({ date: `2026-10-${String(d).padStart(2, "0")}`, metricKey: `m${String(k).padStart(2, "0")}`, label: `Figure ${k}`, unit: "count", currency: null, value: BigInt(d * k) });
      }
    }
    const daily = foldDaily(rows);
    const big: ReportData = { tenantName: "Many Rows", month: "2026-10", daily, totals: computeTotals(daily) };
    const pdf = await readPdf(await buildPdf(big));
    expect(pdf.pages).toBeGreaterThan(1);
    expect(pdf.lines).toContain("2026-10-28 28 56 84 112 140");
    expect(pdf.lines).toContain("2026-10-28 308 336");
  });

  it("pdf: a tenant name outside Latin-1 does not throw", async () => {
    expect(pdfSafe("Café 日本")).toBe("Café ??");
    const pdf = await readPdf(await buildPdf(sampleData({ tenantName: "日本の店" })));
    expect(pdf.text).toContain("????");
  });

  it("pdf: curly quotes, dashes and the other characters the font can write are printed", async () => {
    const name = "Joe\u2019s Caf\u00e9 \u2013 \u201cCebu\u201d \u2014 \u20ac\u2026\u2122";
    expect(pdfSafe(name)).toBe(name);
    const pdf = await readPdf(await buildPdf(sampleData({ tenantName: name })));
    expect(pdf.text).toContain("Joe\u2019s Caf\u00e9 \u2013");
    expect(pdfSafe("a\u0081b\u007fc")).toBe("a?b?c");
  });

  it("every format carries the summary and its source, and no setup reason", async () => {
    const summary = { source: "template" as const, headline: "Stored figures for October 2026", highlights: ["Orders totalled 38 over 3 days with data."], fallbackReason: "no model key is configured" };
    const csv = readCsv(buildCsv(data, summary));
    expect(csv).toContainEqual(["summary_source", "template", "", "", "", ""]);
    expect(csv).toContainEqual(["summary", "Orders totalled 38 over 3 days with data.", "", "", "", ""]);
    const { sheets } = await readXlsx(await buildXlsx(data, summary));
    expect(sheets.Summary).toContainEqual(["Summary source", "template"]);
    const pdf = await readPdf(await buildPdf(data, summary));
    expect(pdf.lines.join("\n")).not.toContain("no model key is configured");
  });

  it("every format names the attached source document", async () => {
    const withDoc: ReportData = { ...data, attachment: { filename: "shopify-export.pdf", objectKey: "tenants/t/reports/2026-10/id-shopify-export.pdf" } };
    expect(readCsv(buildCsv(withDoc))).toContainEqual(["source_document", "shopify-export.pdf", "", "", "", ""]);
    expect(readCsv(buildCsv(withDoc)).flat().join("\n")).not.toContain("tenants/");
    const summary = (await readXlsx(await buildXlsx(withDoc))).sheets.Summary;
    expect(summary).toContainEqual(["Source document", "shopify-export.pdf"]);
    expect(summary.flat().join("\n")).not.toContain("tenants/");
    expect((await readPdf(await buildPdf(withDoc))).lines.join("\n")).toContain("shopify-export.pdf");
  });
});

describe("the days a month was read", () => {
  it("does not call a store that is read up to date stopped", () => {
    expect(partMonth("2026-10", "2026-10-09", "2026-01-01", "2026-10-09")).toBeUndefined();
    expect(partMonth("2026-10", "2026-11-05", "2026-01-01", "2026-11-01")).toBeUndefined();
    expect(partMonth("2026-10", "2026-11-05", "2026-01-01", null)).toBeUndefined();
    expect(readThroughDay("2026-10", "2026-12-01")).toBe(31);
  });

  it("names the last day read, in a finished month and a running one", () => {
    expect(partMonth("2026-11", "2026-12-05", "2026-01-01", "2026-11-21")).toBe("1 to 20 November only: the store has not been read in full after 20 November 2026");
    expect(partMonth("2026-11", "2026-11-25", "2026-11-02", "2026-11-21")).toBe(
      "2 to 20 November only: the stored figures begin on 2 November 2026, and the store has not been read in full after 20 November 2026",
    );
    expect(partMonth("2026-12", "2026-12-05", "2026-01-01", "2026-11-21")).toBe("no sales figures: the store has not been read in full after 20 November 2026");
  });

  it("names each figure an account that began later feeds", () => {
    expect(lateWords([])).toBeUndefined();
    expect(lateWords([{ label: "Ad spend", first: "2026-10-31" }, { label: "Clicks", first: "2026-10-31" }])).toBe(
      "Ad spend and Clicks are not whole before 31 October 2026: an account reporting them is read from that day.",
    );
  });
});
