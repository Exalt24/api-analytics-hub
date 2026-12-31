/**
 * The month laid out the way a client reads it: one row for each day, one column for each figure, and the average order value
 * beside them. The CSV and the PDF both draw this, so they cannot disagree.
 */
import { averageMinor } from "@/lib/average";
import type { Comparison, DailyRow, TotalRow } from "@/lib/report/data";
import type { Unit } from "@/lib/report/format";

export type Column = { id: string; metricKey: string; label: string; unit: Unit; currency: string | null };
export type Cells = (bigint | undefined)[];
export type Wide = { columns: Column[]; rows: { date: string; cells: Cells }[]; totals: Cells };

export const AOV_KEY = "average_order_value";

/** The order the dashboard shows the figures in; anything else follows, by name. */
const FIRST = ["orders", "gross_sales", "refunds", "net_sales"];
const rank = (key: string): number => (FIRST.indexOf(key) + FIRST.length + 1) % (FIRST.length + 1);

const columnId = (metricKey: string, currency: string | null): string => `${metricKey}|${currency ?? ""}`;

/** Gross sales over orders, rounded as everywhere else (lib/average.ts). Only when the money is in one currency. */
export function averageOrder(rows: readonly (Pick<TotalRow, "metricKey" | "currency"> & { amount: bigint })[]): { value: bigint; currency: string | null } | undefined {
  const gross = rows.filter((r) => r.metricKey === "gross_sales");
  const orders = rows.filter((r) => r.metricKey === "orders").reduce((sum, r) => sum + r.amount, 0n);
  if (gross.length !== 1 || orders <= 0n) return undefined;
  return { value: averageMinor(gross[0].amount, orders), currency: gross[0].currency };
}

export function wide(daily: readonly DailyRow[], totals: readonly TotalRow[]): Wide {
  const columns: Column[] = totals
    .map((t) => ({ id: columnId(t.metricKey, t.currency), metricKey: t.metricKey, label: t.label, unit: t.unit, currency: t.currency }))
    .sort((a, b) => rank(a.metricKey) - rank(b.metricKey) || a.metricKey.localeCompare(b.metricKey) || (a.currency ?? "").localeCompare(b.currency ?? ""));
  const sold = columns.filter((c) => c.metricKey === "gross_sales");
  const withAverage = sold.length === 1 && columns.some((c) => c.metricKey === "orders");
  if (withAverage) columns.push({ id: columnId(AOV_KEY, sold[0].currency), metricKey: AOV_KEY, label: "Avg order value", unit: "minor_currency", currency: sold[0].currency });

  const cellsOf = (values: ReadonlyMap<string, bigint>, rows: Parameters<typeof averageOrder>[0]): Cells =>
    columns.map((c) => (c.metricKey === AOV_KEY ? averageOrder(rows)?.value : values.get(c.id)));

  const days = new Map<string, DailyRow[]>();
  for (const r of daily) {
    const day = days.get(r.date);
    if (day) day.push(r);
    else days.set(r.date, [r]);
  }
  return {
    columns,
    rows: [...days.entries()]
      .sort((a, b) => a[0].localeCompare(b[0]))
      .map(([date, rows]) => ({
        date,
        cells: cellsOf(
          new Map(rows.map((r) => [columnId(r.metricKey, r.currency), r.value])),
          rows.map((r) => ({ metricKey: r.metricKey, currency: r.currency, amount: r.value })),
        ),
      })),
    totals: cellsOf(
      new Map(totals.map((t) => [columnId(t.metricKey, t.currency), t.total])),
      totals.map((t) => ({ metricKey: t.metricKey, currency: t.currency, amount: t.total })),
    ),
  };
}

/** "up 12%", "down 3%" or "no change"; undefined when there is nothing to compare with. */
export function percentChange(current: bigint | undefined, previous: bigint | undefined): string | undefined {
  if (current === undefined || previous === undefined || previous === 0n) return undefined;
  const percent = Math.round((Number(current - previous) / Math.abs(Number(previous))) * 100);
  if (percent === 0) return "no change";
  return `${percent > 0 ? "up" : "down"} ${Math.abs(percent)}%`;
}

function figureOf(column: Pick<Column, "metricKey" | "currency">, rows: readonly TotalRow[]): bigint | undefined {
  return column.metricKey === AOV_KEY
    ? averageOrder(rows.map((r) => ({ metricKey: r.metricKey, currency: r.currency, amount: r.total })))?.value
    : rows.find((r) => r.metricKey === column.metricKey && r.currency === column.currency)?.total;
}

/** How one column of the month moved against the comparison's earlier days. */
export function columnChange(column: Pick<Column, "metricKey" | "currency">, against: Pick<Comparison, "current" | "previous"> | undefined): string | undefined {
  if (!against) return undefined;
  return percentChange(figureOf(column, against.current), figureOf(column, against.previous));
}

/** The figure a change is of, when it is not the month's total printed beside it: a running month is compared over its full days only. */
export function comparedFigure(column: Pick<Column, "metricKey" | "currency">, against: Comparison | undefined, total: bigint): bigint | undefined {
  if (!against?.days || columnChange(column, against) === undefined) return undefined;
  const compared = figureOf(column, against.current);
  return compared === total ? undefined : compared;
}
