import { describe, expect, it } from "vitest";
import type { KpiPoint } from "@/lib/api";
import { byDay, totals } from "@/lib/kpis";

const pt = (
  observed_on: string,
  metric_key: string,
  value_numeric: number,
  currency: string | null = null,
): KpiPoint => ({ observed_on, metric_key, value_numeric, currency });

describe("totals", () => {
  it("sums orders, gross, refunds and net across days", () => {
    const t = totals([
      pt("2026-01-01", "orders", 1),
      pt("2026-01-02", "orders", 2),
      pt("2026-01-01", "gross_sales", 1000, "USD"),
      pt("2026-01-02", "gross_sales", 1500, "USD"),
      pt("2026-01-01", "refunds", 100, "USD"),
      pt("2026-01-02", "refunds", 50, "USD"),
      pt("2026-01-01", "net_sales", 900, "USD"),
      pt("2026-01-02", "net_sales", 1450, "USD"),
    ]);
    expect(t.orders).toEqual({ value: 3, currency: null });
    expect(t.gross_sales).toEqual({ value: 2500, currency: "USD" });
    expect(t.refunds).toEqual({ value: 150, currency: "USD" });
    expect(t.net_sales).toEqual({ value: 2350, currency: "USD" });
  });

  it("derives average order value from gross over orders, rounding down when it does not divide evenly", () => {
    const t = totals([
      pt("2026-01-01", "gross_sales", 1200, "USD"),
      pt("2026-01-02", "gross_sales", 800, "USD"),
      pt("2026-01-01", "orders", 2),
      pt("2026-01-02", "orders", 1),
      // A stored daily average must be ignored, not summed or averaged.
      pt("2026-01-01", "avg_order_value", 600, "USD"),
      pt("2026-01-02", "avg_order_value", 800, "USD"),
    ]);
    // 2000 / 3 = 666.67, floored to 666 minor units
    expect(t.avg_order_value).toEqual({ value: 666, currency: "USD" });
  });

  it("returns a null average order value when there are no orders", () => {
    const t = totals([
      pt("2026-01-01", "gross_sales", 500, "USD"),
      pt("2026-01-01", "orders", 0),
      pt("2026-01-01", "avg_order_value", 0, "USD"),
    ]);
    expect(t.avg_order_value.value).toBeNull();
  });

  it("averages buyers per day over the days that have a value, rounded", () => {
    const t = totals([
      pt("2026-01-01", "customers", 3),
      pt("2026-01-02", "customers", 2),
      pt("2026-01-03", "customers", 4),
      pt("2026-01-04", "customers", 0),
    ]);
    // 9 / 4 = 2.25 -> 2, and not the sum of 9
    expect(t.customers).toEqual({ value: 2, currency: null });

    const odd = totals([
      pt("2026-01-01", "customers", 1),
      pt("2026-01-02", "customers", 2),
    ]);
    // 1.5 rounds to 2
    expect(odd.customers.value).toBe(2);
  });

  it("returns null, not zero, for a metric with no points", () => {
    const t = totals([pt("2026-01-01", "orders", 4)]);
    expect(t.orders.value).toBe(4);
    expect(t.gross_sales).toEqual({ value: null, currency: null });
    expect(t.refunds).toEqual({ value: null, currency: null });
    expect(t.net_sales).toEqual({ value: null, currency: null });
    expect(t.customers).toEqual({ value: null, currency: null });
  });

  it("returns null for every metric given no points at all", () => {
    const t = totals([]);
    for (const key of ["orders", "gross_sales", "refunds", "net_sales", "avg_order_value", "customers"]) {
      expect(t[key]).toEqual({ value: null, currency: null });
    }
  });
});

describe("byDay", () => {
  it("puts the newest day first and groups metrics by day", () => {
    const rows = byDay([
      pt("2026-01-01", "orders", 1),
      pt("2026-01-03", "orders", 3),
      pt("2026-01-02", "orders", 2),
      pt("2026-01-03", "customers", 7),
    ]);
    expect(rows.map((r) => r.day)).toEqual(["2026-01-03", "2026-01-02", "2026-01-01"]);
    expect(rows[0].values.orders.value_numeric).toBe(3);
    expect(rows[0].values.customers.value_numeric).toBe(7);
    expect(rows[2].values.customers).toBeUndefined();
  });

  it("returns an empty list for no points", () => {
    expect(byDay([])).toEqual([]);
  });
});

describe("average order value with none stored", () => {
  it("is still worked out from the gross sales and orders that are shown", () => {
    const t = totals([pt("2026-01-01", "gross_sales", 3000, "USD"), pt("2026-01-01", "orders", 4)]);
    expect(t.avg_order_value).toEqual({ value: 750, currency: "USD" });
  });
});
