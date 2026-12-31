// What the file of a month says when it holds money in two currencies, and in one.
import { describe, expect, it } from "vitest";
import { buildCsv } from "@/lib/report/csv";
import type { ReportData } from "@/lib/report/data";

const data = (currencies: [string, string]): ReportData => ({
  tenantName: "Test",
  month: "2026-10",
  daily: [
    { date: "2026-10-02", label: "x", metricKey: "ad_spend", unit: "minor_currency", currency: currencies[0], value: 1250n },
    { date: "2026-10-02", label: "x", metricKey: "gross_sales", unit: "minor_currency", currency: currencies[1], value: 9900n },
  ],
  totals: [
    { metricKey: "ad_spend", label: "x", unit: "minor_currency", currency: currencies[0], total: 1250n, daysWithData: 1 },
    { metricKey: "gross_sales", label: "x", unit: "minor_currency", currency: currencies[1], total: 9900n, daysWithData: 1 },
  ],
});

describe("money columns in a downloaded month", () => {
  it("carry their currency in the name when the file holds two", () => {
    const header = buildCsv(data(["USD", "NZD"])).split("\r\n")[0];
    expect(header).toContain("ad_spend_USD");
    expect(header).toContain("gross_sales_NZD");
  });

  it("keep the plain name when it holds one", () => {
    const header = buildCsv(data(["USD", "USD"])).split("\r\n")[0];
    expect(header).toContain("ad_spend");
    expect(header).not.toContain("_USD");
  });
});