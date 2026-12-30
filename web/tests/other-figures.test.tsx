// @vitest-environment jsdom
/** The figures of platforms the cards have no place for: how each unit is read, what may be added up and what may not. */
import { act } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it } from "vitest";
import { OtherFigures, columnsOf, hasCore, headline, otherCsv, otherPoints, shownValue } from "@/components/OtherFigures";
import type { KpiPoint, MetricInfo } from "@/lib/api";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const catalog: Record<string, MetricInfo> = {
  odoo_order_amount: { label: "Odoo sales amount", unit: "minor_currency", kind: "delta" },
  harvest_hours: { label: "Hours tracked", unit: "seconds", kind: "delta" },
  search_position: { label: "Average position", unit: "ratio", kind: "gauge" },
  followers: { label: "Followers", unit: "count", kind: "gauge" },
  orders: { label: "Orders", unit: "count", kind: "delta" },
};
const point = (day: string, metric_key: string, value_numeric: number, currency: string | null = null): KpiPoint => ({ observed_on: day, metric_key, value_numeric, currency });

describe("platform figures", () => {
  it("leaves the sales cards their own figures and takes only what the server can name", () => {
    const points = [point("2026-12-01", "orders", 3), point("2026-12-01", "harvest_hours", 5400), point("2026-12-01", "unnamed", 1)];
    expect(otherPoints(points, catalog).map((p) => p.metric_key)).toEqual(["harvest_hours"]);
    expect(otherPoints(points, undefined)).toEqual([]);
    expect(hasCore(points)).toBe(true);
    expect(hasCore([point("2026-12-01", "harvest_hours", 1)])).toBe(false);
  });

  it("reads each unit as it is stored", () => {
    expect(shownValue(15550, "minor_currency", "USD")).toBe("$155.50");
    expect(shownValue(5400, "seconds", null)).toBe("1.5 h");
    expect(shownValue(12345, "ratio", null)).toBe("12.3");
    expect(shownValue(2500, "milli_count", null)).toBe("2.5");
    expect(shownValue(1234, "count", null)).toBe("1,234");
  });

  it("adds what happened on days, takes the newest day of a standing figure and never adds two positions", () => {
    const columns = columnsOf(
      [point("2026-12-01", "harvest_hours", 3600), point("2026-12-02", "harvest_hours", 1800), point("2026-12-01", "followers", 10), point("2026-12-02", "followers", 12),
        point("2026-12-02", "followers", 8), point("2026-12-02", "search_position", 3000), point("2026-12-02", "search_position", 5000)],
      catalog,
    );
    const by = Object.fromEntries(columns.map((c) => [c.label, headline(c)]));
    expect(by["Hours tracked"]).toEqual({ value: 5400, day: null });
    expect(by.Followers).toEqual({ value: 20, day: "2026-12-02" });
    expect(by["Average position"]).toEqual({ value: null, day: "2026-12-02" });
  });

  it("keeps two currencies apart, in the columns and in the file", () => {
    const points = [point("2026-12-01", "odoo_order_amount", 100, "USD"), point("2026-12-01", "odoo_order_amount", 200, "NZD")];
    const columns = columnsOf(points, catalog);
    expect(columns.map((c) => c.label)).toEqual(["Odoo sales amount (NZD)", "Odoo sales amount (USD)"]);
    expect(otherCsv(columns, ["2026-12-01", "2026-11-30"]).split("\n")).toEqual(['day,"Odoo sales amount (NZD) NZD","Odoo sales amount (USD) USD"', '2026-12-01,"NZ$2.00","$1.00"', "2026-11-30,,", ""]);
  });

  it("draws a card and a day row for what is stored", async () => {
    const host = document.createElement("div");
    const root = createRoot(host);
    await act(async () => root.render(<OtherFigures points={[point("2026-12-01", "odoo_order_amount", 8000, "USD"), point("2026-12-02", "odoo_order_amount", 9500, "USD")]} catalog={catalog} fileName="x.csv" />));
    expect(host.querySelector(".card-value")?.textContent).toBe("$175.00");
    expect([...host.querySelectorAll("tbody th")].map((h) => h.textContent)).toEqual(["2026-12-02", "2026-12-01"]);
    act(() => root.unmount());
  });
});
