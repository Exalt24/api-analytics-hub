/**
 * Turning the API's long list of points into the handful of numbers a dashboard
 * shows, kept out of the components on purpose.
 *
 * WHY THE AGGREGATION RULE DEPENDS ON THE METRIC. Summing orders across a window
 * is right; summing average order value across a window is nonsense, because an
 * average of averages is not the average. The same trap applies to any
 * point-in-time gauge such as a follower count, where the meaningful figure is
 * the latest value or the delta, never the total. So each metric declares how it
 * combines and the reducer obeys that, rather than every caller remembering.
 */

import { averageMinor } from "@/lib/average";
import { HALF_A_MONTH, daysIn, firstDayStored } from "@/lib/history";
import { csvCell } from "@/lib/report/csv";
import { percentMoved, plainAmount } from "@/lib/report/format";
import type { KpiPoint } from "./api";

export type Aggregation = "sum" | "latest" | "derived_aov" | "daily_average";

export type MetricSpec = {
  key: string;
  label: string;
  aggregation: Aggregation;
  kind: "money" | "count";
};

/**
 * The five the dashboard shows. Order is display order.
 *
 * avg_order_value is DERIVED here rather than summed, even though the connector
 * also stores it per day: gross over orders for the whole window is the correct
 * window figure, and adding up daily averages is the classic wrong answer that
 * still renders a plausible number.
 */
export const METRICS: MetricSpec[] = [
  { key: "orders", label: "Orders", aggregation: "sum", kind: "count" },
  { key: "gross_sales", label: "Gross sales", aggregation: "sum", kind: "money" },
  { key: "refunds", label: "Refunds", aggregation: "sum", kind: "money" },
  { key: "net_sales", label: "Net sales", aggregation: "sum", kind: "money" },
  {
    key: "avg_order_value",
    label: "Avg order value",
    aggregation: "derived_aov",
    kind: "money",
  },
  /**
   * A DISTINCT COUNT IS NOT ADDITIVE, and this one shipped wrong before it was
   * caught by checking the rendered number against the store.
   *
   * The card summed the daily distinct-buyer counts and showed 9. The real number
   * of distinct buyers across the same window is 5, because the same person
   * ordered on more than one day and got counted once per day. Nothing in the
   * response looks wrong: every daily figure is correct, and the total is a
   * plausible number that is simply not the thing the label claims.
   *
   * A window-distinct CANNOT be derived from daily distincts at all. Getting it
   * needs either the identities kept per day, or an aggregate computed over the
   * window at source. Neither is free, so the card shows the honest figure the
   * stored data does support, buyers per day, and the exact daily values stay in
   * the table below it.
   */
  {
    key: "customers",
    label: "Buyers per day",
    aggregation: "daily_average",
    kind: "count",
  },
];

export type Totals = Record<
  string,
  /** `mixed`: the money is held in more than one currency, so there is no one figure for it. */
  /** `exact`: the figure before it was rounded to be shown, which a change is worked out from. */
  { value: number | null; currency: string | null; mixed?: true; exact?: number }
>;

const sumOf = (points: readonly KpiPoint[]): number => points.reduce((a, p) => a + p.value_numeric, 0);
/** An order value in minor units, rounded as the exports and the monthly deck round it. */
const orderValue = (gross: number, orders: number): number => Number(averageMinor(BigInt(gross), BigInt(orders)));
/**
 * The currencies money is really held in. A day without a sale is stored as zero in the store's currency, and nothing in one currency adds to any
 * other, so zeros only name a currency when there is nothing else, and then always the same one, so that one row does not mix two signs.
 */
export function heldCurrencies(points: readonly KpiPoint[]): string[] {
  const money = points.filter((p) => p.currency);
  const sold = money.filter((p) => p.value_numeric !== 0);
  const named = [...new Set((sold.length > 0 ? sold : money).map((p) => p.currency as string))].sort();
  return sold.length > 0 ? named : named.slice(0, 1);
}

/**
 * One figure for each day and metric. With all connections shown, two stores report the same metric on the same day: their figures are added,
 * not one left in place of the other. Money in two currencies cannot be added, so that day has no figure. The day's order value is its own
 * gross sales over its own orders.
 */
export function combine(points: readonly KpiPoint[]): KpiPoint[] {
  const groups = new Map<string, KpiPoint[]>();
  for (const p of points) {
    const id = `${p.observed_on} ${p.metric_key}`;
    const group = groups.get(id);
    if (group) group.push(p);
    else groups.set(id, [p]);
  }
  const combined = new Map<string, KpiPoint>();
  const shared: KpiPoint[] = [];
  for (const [id, group] of groups) {
    const first = group[0];
    if (group.length === 1) combined.set(id, first);
    else if (first.metric_key === "avg_order_value") shared.push(first);
    else if (heldCurrencies(group).length <= 1) combined.set(id, { ...first, value_numeric: sumOf(group), currency: heldCurrencies(group)[0] ?? null });
  }
  for (const p of shared) {
    const gross = combined.get(`${p.observed_on} gross_sales`);
    const orders = combined.get(`${p.observed_on} orders`);
    if (gross && orders && orders.value_numeric > 0) {
      combined.set(`${p.observed_on} avg_order_value`, { ...p, value_numeric: orderValue(gross.value_numeric, orders.value_numeric), currency: gross.currency });
    }
  }
  return [...combined.values()];
}

/** One day's money in each currency it holds: two currencies cannot be added, so the day table says both. */
export function moneyByCurrency(points: readonly KpiPoint[], day: string, metric: string): { currency: string; value: number }[] {
  const group = points.filter((p) => p.observed_on === day && p.metric_key === metric);
  return heldCurrencies(group).map((currency) => ({ currency, value: group.filter((p) => p.currency === currency).reduce((sum, p) => sum + p.value_numeric, 0) }));
}

export function totals(points: KpiPoint[]): Totals {
  const byMetric = new Map<string, KpiPoint[]>();
  for (const p of combine(points)) {
    const list = byMetric.get(p.metric_key) ?? [];
    list.push(p);
    byMetric.set(p.metric_key, list);
  }

  const out: Totals = {};
  for (const spec of METRICS) {
    // the window's order value needs gross sales and orders, not stored daily averages, which some connections do not keep
    const source = spec.aggregation === "derived_aov" ? "gross_sales" : spec.key;
    // two currencies are said as that even when every day holds both, so no day is left to add up
    const held = heldCurrencies(points.filter((p) => p.metric_key === source));
    if (spec.kind === "money" && held.length > 1) {
      out[spec.key] = { value: null, currency: null, mixed: true };
      continue;
    }
    const rows = byMetric.get(source);
    if (!rows || rows.length === 0) {
      // null, never zero. A metric the connection is not permitted to read must
      // not render as a real figure of zero, which is indistinguishable from a
      // genuinely quiet week.
      out[spec.key] = { value: null, currency: null };
      continue;
    }
    const currency = held[0] ?? null;

    if (spec.aggregation === "sum") {
      out[spec.key] = {
        value: rows.reduce((a, r) => a + r.value_numeric, 0),
        currency,
      };
    } else if (spec.aggregation === "daily_average") {
      // Mean over the days that HAVE a value, not over the window length. A day
      // with no data is unknown, not zero, and dividing by the window would drag
      // the average down every time a sync was skipped.
      const total = rows.reduce((a, r) => a + r.value_numeric, 0);
      out[spec.key] = { value: Math.round(total / rows.length), currency: null, exact: total / rows.length };
    } else if (spec.aggregation === "latest") {
      const newest = [...rows].sort((a, b) =>
        a.observed_on < b.observed_on ? 1 : -1,
      )[0];
      out[spec.key] = { value: newest.value_numeric, currency };
    } else {
      const gross = rows.reduce((a, r) => a + r.value_numeric, 0);
      const orders = (byMetric.get("orders") ?? []).reduce(
        (a, r) => a + r.value_numeric,
        0,
      );
      out[spec.key] = { value: orders > 0 ? orderValue(gross, orders) : null, currency };
    }
  }
  return out;
}

/** One row per day, for the table under the cards. */
export function byDay(points: KpiPoint[]): {
  day: string;
  values: Record<string, KpiPoint>;
}[] {
  const days = new Map<string, Record<string, KpiPoint>>();
  for (const p of combine(points)) {
    const row = days.get(p.observed_on) ?? {};
    row[p.metric_key] = p;
    days.set(p.observed_on, row);
  }
  // the day's order value from its own gross sales and orders, as the cards and the reports work it out, so a store that keeps no daily average still has one
  for (const row of days.values()) {
    const gross = row.gross_sales;
    const orders = row.orders;
    if (gross && orders && orders.value_numeric > 0) {
      row.avg_order_value = { ...gross, metric_key: "avg_order_value", value_numeric: orderValue(gross.value_numeric, orders.value_numeric) };
    } else if (orders?.value_numeric === 0) {
      // no order, no order value, whatever an earlier sync stored for the day
      delete row.avg_order_value;
    }
  }
  return [...days.entries()]
    .sort((a, b) => (a[0] < b[0] ? 1 : -1))
    .map(([day, values]) => ({ day, values }));
}

export type DayRow = ReturnType<typeof byDay>[number];
export type DaySort = { key: string; descending: boolean };

/** The day table in the order a person asked for: by day, or by one figure. A day with no figure goes last either way, since it is unknown and not zero. */
export function sortDays(rows: readonly DayRow[], sort: DaySort): DayRow[] {
  const value = (r: DayRow) => (sort.key === "day" ? r.day : r.values[sort.key]?.value_numeric);
  return [...rows].sort((a, b) => {
    const x = value(a);
    const y = value(b);
    if (x === y) return a.day < b.day ? 1 : -1;
    if (x === undefined) return 1;
    if (y === undefined) return -1;
    return (x < y ? -1 : 1) * (sort.descending ? -1 : 1);
  });
}

/**
 * The day table as CSV: money in plain decimal units with its currency in the last column, an unknown figure left empty. When `points` hold money
 * in more than one currency the day rows cannot, so each money figure then has a column for each currency, named as on Reports.
 */
export function daysCsv(rows: readonly DayRow[], today?: string, points: readonly KpiPoint[] = [], readTo: string | null = null): string {
  // money a platform reports in its own currency is no column here, so it does not set the layout
  const shown = new Set(METRICS.filter((m) => m.kind === "money").map((m) => m.key));
  const held = heldCurrencies(points.filter((p) => shown.has(p.metric_key)));
  if (held.length > 1) return daysCsvByCurrency(rows, held, points, today, readTo);
  // the last column says which day is not over or not read in full, so that its figures are not read as a fall
  const lines = [["day", ...METRICS.map((m) => m.key), "currency", "note"].join(",")];
  for (const row of rows) {
    const currency = METRICS.map((m) => row.values[m.key]?.currency).find(Boolean) ?? "";
    const cells = METRICS.map((m) => {
      const p = row.values[m.key];
      if (!p) return "";
      return plainAmount(BigInt(Math.round(p.value_numeric)), m.kind === "money" ? "minor_currency" : "count", p.currency);
    });
    lines.push([csvCell(row.day), ...cells, csvCell(currency), dayNote(row.day, today, readTo)].join(","));
  }
  return lines.join("\r\n") + "\r\n";
}

/** What is to be said of a day's figures: nothing for a day read in full. `readTo` is the first day that was not. */
export function dayNote(day: string, today: string | undefined, readTo: string | null): string {
  if (day === today) return "today not complete";
  return readTo !== null && day >= readTo ? "not read in full" : "";
}

/** No average order value: it cannot be worked out from days that mix stores, and Reports leaves it out too. */
function daysCsvByCurrency(rows: readonly DayRow[], currencies: readonly string[], points: readonly KpiPoint[], today?: string, readTo: string | null = null): string {
  const each = new Map(currencies.map((c) => [c, new Map(byDay(points.filter((p) => p.currency === c)).map((r) => [r.day, r.values]))]));
  const columns = METRICS.filter((m) => m.aggregation !== "derived_aov").flatMap((m): { key: string; currency: string | null; name: string }[] =>
    m.kind === "money" ? currencies.map((currency) => ({ key: m.key, currency, name: `${m.key}_${currency}` })) : [{ key: m.key, currency: null, name: m.key }],
  );
  const lines = [["day", ...columns.map((c) => c.name), "note"].join(",")];
  for (const row of rows) {
    const cells = columns.map((c) => {
      const p = c.currency === null ? row.values[c.key] : each.get(c.currency)?.get(row.day)?.[c.key];
      return p ? plainAmount(BigInt(Math.round(p.value_numeric)), c.currency === null ? "count" : "minor_currency", c.currency) : "";
    });
    lines.push([csvCell(row.day), ...cells, dayNote(row.day, today, readTo)].join(","));
  }
  return lines.join("\r\n") + "\r\n";
}

/** The days a downloaded file is named for: the window or month asked, and where its figures start when that is later than asked. */
export function fileSpan(month: string | null, days: number, partFrom: number, shortFrom: string | null): string {
  if (month) return partFrom > 1 ? `${month}-from-${month}-${String(partFrom).padStart(2, "0")}` : month;
  return shortFrom ? `${days}-days-from-${shortFrom}` : `${days}-days`;
}

/** A date as the API writes it, moved by a number of days. */
export function shiftDay(day: string, by: number): string {
  const d = new Date(`${day}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + by);
  return d.toISOString().slice(0, 10);
}

/**
 * The last `days` full days against the `days` before them. Today is left out of both, because it is still filling up and would read as a
 * drop. Null when the stored figures do not reach back far enough for the earlier period to be a whole one. `began` is the first day of the figures
 * that begin last (the store's, when ads reach further back). `readTo` is the first day not read in full: it and the days after it are left out of
 * both periods, so each holds the same number of days, and there is no comparison when less than half of the period has been read.
 */
export function compare(points: readonly KpiPoint[], today: string, days: number, began?: string | null, readTo?: string | null): { current: Totals; previous: Totals; through: string | null } | null {
  const start = shiftDay(today, -days);
  const before = shiftDay(today, -2 * days);
  // a day or so missing at the far end still compares, half a period does not
  const reaches = shiftDay(before, Math.floor(days / 10));
  if (!points.some((p) => p.observed_on <= reaches) || (began && began > reaches)) return null;
  const until = readTo && readTo < today ? readTo : today;
  let read = 0;
  while (read < days && shiftDay(start, read) < until) read += 1;
  if (read * 2 < days) return null;
  return {
    current: totals(points.filter((p) => p.observed_on >= start && p.observed_on < shiftDay(start, read))),
    previous: totals(points.filter((p) => p.observed_on >= before && p.observed_on < shiftDay(before, read))),
    through: read < days ? shiftDay(start, read - 1) : null,
  };
}

/**
 * A calendar month against the one before, over days `from` to `through` of each (`through` null: the whole months). A month still running is
 * compared over its full days only. `began` is the first day anything is stored for: when that is part way through the month before, only the
 * days both months have are compared, and not at all when less than half of the earlier month is there. Null when there is nothing to compare.
 */
export function compareMonth(points: readonly KpiPoint[], earlier: readonly KpiPoint[], month: string, today: string, began?: string | null, readTo?: string | null): { current: Totals; previous: Totals; from: number; through: number | null } | null {
  const before = monthBefore(month);
  // a store that began inside the month shown is in none of the month before
  if (began?.startsWith(month)) return null;
  const from = firstDayStored(before, began);
  if (from > HALF_A_MONTH) return null;
  // the first day of the month not read in full ends it, as today does
  const until = readTo && readTo < today ? readTo : today;
  if (until.slice(0, 7) < month) return null;
  let through = until.slice(0, 7) === month ? Number(until.slice(8)) - 1 : null;
  if (from > 1) through = Math.min(through ?? 31, daysIn(before), daysIn(month));
  const kept = (p: KpiPoint) => {
    const day = Number(p.observed_on.slice(8));
    return day >= from && (through === null || day <= through);
  };
  const current = points.filter(kept);
  const previous = earlier.filter(kept);
  if (current.length === 0 || previous.length === 0) return null;
  return { current: totals(current), previous: totals(previous), from, through };
}

/** The days of a month, `YYYY-MM-DD`, up to and including `today` when the month is still running. */
export function monthDays(month: string, today: string): string[] {
  const out: string[] = [];
  for (let day = `${month}-01`; day.startsWith(month) && day <= today; day = shiftDay(day, 1)) out.push(day);
  return out;
}

/** The month before, `YYYY-MM`. */
export function monthBefore(month: string): string {
  return shiftDay(`${month}-01`, -1).slice(0, 7);
}

/**
 * How one figure moved: "Up 12%", "Down 3%", "No change", or what there was nothing to compare with. `earlier` names the earlier one, a
 * number standing for "the N days before". `figure` is given when the figure compared is not the one on the card (the card also holds today), and is then said.
 */
export function changeText(current: number | null | undefined, previous: number | null | undefined, earlier: number | string, figure?: { days: string; text: string }): string | undefined {
  if (current === null || current === undefined || previous === null || previous === undefined) return undefined;
  const period = typeof earlier === "number" ? `the ${earlier} days before` : earlier;
  const moved = current === previous ? `No change on ${period}` : previous === 0 ? `None in ${period}` : `${current > previous ? "Up" : "Down"} ${percentMoved(current - previous, previous)} on ${period}`;
  // the figure comes with its days in front of it: after the words "the 7 days before" it reads as the earlier total
  return figure ? `${figure.days[0].toUpperCase()}${figure.days.slice(1)}: ${figure.text}, ${moved[0].toLowerCase()}${moved.slice(1)}` : moved;
}
