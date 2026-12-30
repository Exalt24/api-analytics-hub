/**
 * The data one export is built from: a tenant's stored daily snapshots for one month
 * and the totals computed from them. Every number in the CSV, the workbook, the PDF
 * and the summary comes from this object, so the three formats cannot disagree.
 */
import { sql } from "kysely";
import type { TenantTx } from "@/lib/server/db";
import { monthBounds, monthName, type Unit } from "@/lib/report/format";

export type DailyRow = {
  date: string;
  metricKey: string;
  label: string;
  unit: Unit;
  currency: string | null;
  value: bigint;
};

export type TotalRow = {
  metricKey: string;
  label: string;
  unit: Unit;
  currency: string | null;
  total: bigint;
  daysWithData: number;
};

export type Attachment = { filename: string; objectKey: string };

/**
 * The month's totals against the month before, over the same days of each. `days` names them ("1 to 29 December") while the month is still
 * running, when `current` is not the month's own total.
 */
export type Comparison = { against: string; current: TotalRow[]; previous: TotalRow[]; days?: string };

/** A month that is still running. `partialDay` is today, when figures for it are already stored. */
export type Unfinished = { note: string; partialDay?: string };

export type ReportData = {
  tenantName: string;
  /** The account's short name, which the file is named after. */
  tenantSlug?: string;
  comparison?: Comparison;
  unfinished?: Unfinished;
  month: string;
  daily: DailyRow[];
  totals: TotalRow[];
  attachment?: Attachment;
};

/** Only these units are exported: a count or an amount of money, both integers. Ratios, seconds and milli counts are not mixed in. */
const EXPORT_UNITS = ["count", "minor_currency"] as const;

export class NoDataError extends Error {
  constructor(month: string) {
    super(`no stored data for ${month}`);
    this.name = "NoDataError";
  }
}

/** Sum rows that share a date, a metric and a currency (two connections can report the same metric the same day). */
export function foldDaily(rows: DailyRow[]): DailyRow[] {
  const byKey = new Map<string, DailyRow>();
  for (const r of rows) {
    const key = `${r.date}|${r.metricKey}|${r.currency ?? ""}`;
    const seen = byKey.get(key);
    if (seen) seen.value += r.value;
    else byKey.set(key, { ...r });
  }
  return [...byKey.values()].sort(
    (a, b) => a.date.localeCompare(b.date) || a.metricKey.localeCompare(b.metricKey) || (a.currency ?? "").localeCompare(b.currency ?? ""),
  );
}

export function computeTotals(daily: DailyRow[]): TotalRow[] {
  const byKey = new Map<string, TotalRow>();
  for (const r of daily) {
    const key = `${r.metricKey}|${r.currency ?? ""}`;
    const seen = byKey.get(key);
    if (seen) {
      seen.total += r.value;
      seen.daysWithData += 1;
    } else {
      byKey.set(key, {
        metricKey: r.metricKey,
        label: r.label,
        unit: r.unit,
        currency: r.currency,
        total: r.value,
        daysWithData: 1,
      });
    }
  }
  return [...byKey.values()].sort(
    (a, b) => a.metricKey.localeCompare(b.metricKey) || (a.currency ?? "").localeCompare(b.currency ?? ""),
  );
}

/** The month before, as YYYY-MM. */
export function monthBefore(month: string): string {
  const d = new Date(`${month}-01T00:00:00Z`);
  d.setUTCMonth(d.getUTCMonth() - 1);
  return d.toISOString().slice(0, 7);
}

/** "1 to 29 December", or "1 December". */
function daySpan(month: string, through: number): string {
  const word = monthName(month).split(" ")[0];
  return through === 1 ? `1 ${word}` : `1 to ${through} ${word}`;
}

/** What to say on an export of a month that is not over, so that its totals are not read as the whole month's. Undefined for a finished month. */
export function unfinishedMonth(month: string, daily: readonly DailyRow[], today?: string): Unfinished | undefined {
  if (today?.slice(0, 7) !== month || daily.length === 0) return undefined;
  const latest = daily.reduce((max, r) => (r.date > max ? r.date : max), daily[0].date);
  const days = daySpan(month, Number(latest.slice(8)));
  return latest >= today ? { note: `${days}, today not complete`, partialDay: today } : { note: `${days}, the month is not over` };
}

/**
 * This month against the one before. While the month is still running, only its full days are compared, against the same days of the
 * month before, so that a part month is never read as a drop. Undefined when either side has no figures.
 */
export function compareMonths(month: string, daily: DailyRow[], earlier: DailyRow[], today?: string): Comparison | undefined {
  const running = today?.slice(0, 7) === month;
  const through = running ? Number(today.slice(8)) - 1 : 31;
  const dayOf = (r: DailyRow): number => Number(r.date.slice(8));
  const current = daily.filter((r) => dayOf(r) <= through);
  const previous = earlier.filter((r) => dayOf(r) <= through);
  if (current.length === 0 || previous.length === 0) return undefined;
  const before = monthName(monthBefore(month));
  const first = through === 1 ? "the first day" : `the first ${through} days`;
  return {
    against: running ? `${first} of ${before}` : before,
    current: computeTotals(current),
    previous: computeTotals(previous),
    ...(running ? { days: daySpan(month, through) } : {}),
  };
}

/**
 * Read one month for the tenant `trx` is scoped to. There is no tenant filter in the
 * query: `trx` came from `withTenant`, so row level security returns only that
 * tenant's rows, and `tenant` returns only that tenant's own row.
 */
export async function readMonthlySnapshot(trx: TenantTx, month: string, today?: string): Promise<ReportData> {
  const tenant = await trx.selectFrom("tenant").select(["name", "slug"]).executeTakeFirst();
  if (!tenant) throw new Error("tenant not visible to this transaction");
  const daily = await readDaily(trx, month);
  if (daily.length === 0) throw new NoDataError(month);
  const comparison = compareMonths(month, daily, await readDaily(trx, monthBefore(month)), today);
  const unfinished = unfinishedMonth(month, daily, today);
  return { tenantName: tenant.name, tenantSlug: tenant.slug, month, daily, totals: computeTotals(daily), ...(comparison ? { comparison } : {}), ...(unfinished ? { unfinished } : {}) };
}

/** One month's stored figures, one row for each day, metric and currency. */
async function readDaily(trx: TenantTx, month: string): Promise<DailyRow[]> {
  const { start, end } = monthBounds(month);
  const rows = await trx
    .selectFrom("metric_snapshot as s")
    .innerJoin("metric as m", "m.key", "s.metric_key")
    .select(["s.metric_key as metricKey", "m.label as label", "m.unit as unit", "s.currency as currency", "s.value_numeric as value"])
    .select(sql<string>`to_char(s.observed_on, 'YYYY-MM-DD')`.as("date"))
    .where("s.observed_on", ">=", start)
    .where("s.observed_on", "<", end)
    .where("m.kind", "=", "delta")
    .where("m.unit", "in", [...EXPORT_UNITS])
    .execute();

  return foldDaily(
    rows.map((r) => ({
      date: r.date,
      metricKey: r.metricKey,
      label: r.label,
      unit: r.unit === "count" ? ("count" as const) : ("minor_currency" as const),
      currency: r.currency,
      value: BigInt(r.value),
    })),
  );
}
