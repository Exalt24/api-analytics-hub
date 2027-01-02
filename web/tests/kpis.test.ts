import { describe, expect, it } from "vitest";
import type { KpiPoint } from "@/lib/api";
import { byDay, changeText, combine, compare, compareMonth, daysCsv, moneyByCurrency, totals } from "@/lib/kpis";
import { averageOrder } from "@/lib/report/wide";

const pt = (
  observed_on: string,
  metric_key: string,
  value_numeric: number,
  currency: string | null = null,
): KpiPoint => ({ observed_on, metric_key, value_numeric, currency });

describe("a day sold in two currencies", () => {
  it("says each currency apart and never adds them", () => {
    const points = [pt("2026-12-01", "gross_sales", 9000, "USD"), pt("2026-12-01", "gross_sales", 1000, "USD"), pt("2026-12-01", "gross_sales", 5000, "EUR")];
    expect(moneyByCurrency(points, "2026-12-01", "gross_sales")).toEqual([{ currency: "EUR", value: 5000 }, { currency: "USD", value: 10000 }]);
    expect(moneyByCurrency(points, "2026-12-02", "gross_sales")).toEqual([]);
  });
});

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

  it("derives average order value from gross over orders, rounded half up when it does not divide evenly", () => {
    const t = totals([
      pt("2026-01-01", "gross_sales", 1200, "USD"),
      pt("2026-01-02", "gross_sales", 800, "USD"),
      pt("2026-01-01", "orders", 2),
      pt("2026-01-02", "orders", 1),
      // A stored daily average must be ignored, not summed or averaged.
      pt("2026-01-01", "avg_order_value", 600, "USD"),
      pt("2026-01-02", "avg_order_value", 800, "USD"),
    ]);
    // 2000 / 3 = 666.67 minor units
    expect(t.avg_order_value).toEqual({ value: 667, currency: "USD" });
  });

  // the monthly deck rounds half up (app/report/monthly.py), so every other place a month's order value is printed does too
  it.each([
    [2339400, 520, 4499], // November of the demo data: 44.9885
    [1999, 2, 1000], // an exact half goes up
    [1000, 3, 333],
    [1998, 4, 500], // 499.5
  ])("gives the same order value for %i over %i on the cards, the day table and the exports", (gross, orders, average) => {
    const points = [pt("2026-11-01", "gross_sales", gross, "USD"), pt("2026-11-01", "orders", orders)];
    expect(totals(points).avg_order_value.value).toBe(average);
    expect(byDay(points)[0].values.avg_order_value.value_numeric).toBe(average);
    // two connections on one day go through combine()
    const two = [pt("2026-11-01", "gross_sales", gross - 1, "USD"), pt("2026-11-01", "gross_sales", 1, "USD"), pt("2026-11-01", "orders", orders), pt("2026-11-01", "orders", 0), pt("2026-11-01", "avg_order_value", 1, "USD"), pt("2026-11-01", "avg_order_value", 2, "USD")];
    expect(combine(two).find((p) => p.metric_key === "avg_order_value")?.value_numeric).toBe(average);
    expect(averageOrder([{ metricKey: "gross_sales", currency: "USD", amount: BigInt(gross) }, { metricKey: "orders", currency: null, amount: BigInt(orders) }])?.value).toBe(BigInt(average));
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
    expect(t.customers).toEqual({ value: 2, currency: null, exact: 2.25 });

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

describe("two connections reporting the same day", () => {
  const twoStores = [
    pt("2026-01-01", "orders", 3),
    pt("2026-01-01", "orders", 1),
    pt("2026-01-01", "gross_sales", 9000, "USD"),
    pt("2026-01-01", "gross_sales", 1000, "USD"),
    pt("2026-01-01", "avg_order_value", 3000, "USD"),
    pt("2026-01-01", "avg_order_value", 1000, "USD"),
  ];

  it("adds them in the day table and the CSV, so both agree with the cards", () => {
    const [day] = byDay(twoStores);
    expect(day.values.orders.value_numeric).toBe(totals(twoStores).orders.value);
    expect(day.values.gross_sales.value_numeric).toBe(10000);
    // the day's order value is its gross sales over its orders, not one store's figure
    expect(day.values.avg_order_value.value_numeric).toBe(2500);
    expect(daysCsv(byDay(twoStores))).toContain("2026-01-01,4,100.00,,,25.00,,USD");
    // the day that is not over is marked, as the screen and the monthly report mark it
    expect(daysCsv(byDay(twoStores), "2026-01-01")).toContain("2026-01-01,4,100.00,,,25.00,,USD,today not complete");
  });

  it("keeps its own currency and order value in the CSV when a platform reports money in another", () => {
    const points = [
      pt("2026-01-01", "odoo_sales_amount", 500, "USD"),
      pt("2026-01-01", "orders", 1),
      pt("2026-01-01", "gross_sales", 4000, "AUD"),
    ];
    const [header, row] = daysCsv(byDay(points), undefined, points).split("\r\n");
    expect(header).toBe("day,orders,gross_sales,refunds,net_sales,avg_order_value,customers,currency,note");
    expect(row).toBe("2026-01-01,1,40.00,,,40.00,,AUD,");
  });

  it("gives no figure for money in two currencies", () => {
    const mixed = [pt("2026-01-01", "gross_sales", 9000, "USD"), pt("2026-01-01", "gross_sales", 1000, "EUR"), pt("2026-01-01", "orders", 2)];
    expect(byDay(mixed)[0].values.gross_sales).toBeUndefined();
    expect(totals(mixed).gross_sales).toEqual({ value: null, currency: null, mixed: true });
  });
});

describe("compare", () => {
  const orders = (day: number, value: number) => pt(`2026-03-${String(day).padStart(2, "0")}`, "orders", value);

  it("sets the last full days against the ones before, with today left out of both", () => {
    const points = [...[1, 2, 3, 4, 5, 6, 7].map((d) => orders(d, 2)), ...[8, 9, 10, 11, 12, 13, 14].map((d) => orders(d, 3)), orders(15, 100)];
    const c = compare(points, "2026-03-15", 7);
    expect(c?.current.orders.value).toBe(21);
    expect(c?.previous.orders.value).toBe(14);
    expect(changeText(c?.current.orders.value, c?.previous.orders.value, 7)).toBe("Up 50% on the 7 days before");
  });

  it("says nothing when the store's figures begin part way through the earlier period, whatever else reaches back", () => {
    const points = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14].map((d) => orders(d, 2));
    expect(compare(points, "2026-03-15", 7, "2026-03-01")).not.toBeNull();
    expect(compare(points, "2026-03-15", 7, "2026-03-04")).toBeNull();
  });

  it("says nothing when the earlier period is not stored", () => {
    expect(compare([orders(10, 1), orders(11, 1)], "2026-03-15", 7)).toBeNull();
  });

  it("words no change, a fall and a start from nothing", () => {
    expect(changeText(5, 5, 7)).toBe("No change on the 7 days before");
    expect(changeText(3, 4, 7)).toBe("Down 25% on the 7 days before");
    expect(changeText(3, 0, 7)).toBe("None in the 7 days before");
    expect(changeText(null, 4, 7)).toBeUndefined();
  });
});

describe("days not read in full are not compared", () => {
  const day = (i: number) => new Date(Date.UTC(2026, 11, 1 + i)).toISOString().slice(0, 10);
  // ten a day from 1 December, read up to and including the 27th: nothing is stored from the 28th on
  const points = Array.from({ length: 27 }, (_, i) => ({ observed_on: day(i), metric_key: "orders", value_numeric: 10, currency: null }));

  it("compares the same number of days of each period", () => {
    const moved = compare(points, day(30), 7, day(0), day(27));
    expect(moved?.through).toBe(day(26));
    expect(moved?.current.orders.value).toBe(40);
    expect(moved?.previous.orders.value).toBe(40);
  });

  it("gives no comparison when less than half of the period has been read", () => {
    expect(compare(points, day(30), 7, day(0), day(26))).toBeNull();
  });

  it("ends a running month at the first day not read", () => {
    const earlier = Array.from({ length: 30 }, (_, i) => ({ observed_on: day(i - 30), metric_key: "orders", value_numeric: 10, currency: null }));
    const moved = compareMonth(points, earlier, "2026-12", day(30), day(-30), day(26));
    expect(moved?.through).toBe(26);
    expect(moved?.current.orders.value).toBe(moved?.previous.orders.value);
    expect(compareMonth(points, earlier, "2026-12", day(30), day(-30), "2026-11-20")).toBeNull();
  });
});
