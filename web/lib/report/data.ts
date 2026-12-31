/**
 * The data one export is built from: a tenant's stored daily snapshots for one month
 * and the totals computed from them. Every number in the CSV, the workbook, the PDF
 * and the summary comes from this object, so the three formats cannot disagree.
 */
import { sql } from "kysely";
import type { TenantTx } from "@/lib/server/db";
import { HALF_A_MONTH, dayWords, daysIn, firstDayStored, spanWords } from "@/lib/history";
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
export type Comparison = { against: string; current: TotalRow[]; previous: TotalRow[]; days?: string; why?: "history"; unread?: string };

/** An account whose first stored or asked day is this many days into the earlier month still counts as read for it. */
const LATE_START_DAYS = 3;

/** A month that is still running. `partialDay` is today, when figures for it are already stored. */
export type Unfinished = { note: string; partialDay?: string };

export type ReportData = {
  tenantName: string;
  /** The account's short name, which the file is named after. */
  tenantSlug?: string;
  comparison?: Comparison;
  unfinished?: Unfinished;
  /** Set for the month the stored figures begin in: which of its days are in it. */
  partial?: string;
  month: string;
  daily: DailyRow[];
  totals: TotalRow[];
  attachment?: Attachment;
};

/** Only these units are exported: a count or an amount of money, both integers. Ratios, seconds and milli counts are not mixed in. */
const EXPORT_UNITS = ["count", "minor_currency", "milli_count"] as const;

export class NoDataError extends Error {
  constructor(
    month: string,
    /** The first day anything is stored for, when there is anything. */
    readonly began?: string | null,
  ) {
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

/** What to say on an export of a month that is not over, so that its totals are not read as the whole month's. Undefined for a finished month. */
export function unfinishedMonth(month: string, daily: readonly DailyRow[], today?: string, began?: string | null): Unfinished | undefined {
  if (today?.slice(0, 7) !== month || daily.length === 0) return undefined;
  const latest = daily.reduce((max, r) => (r.date > max ? r.date : max), daily[0].date);
  const days = spanWords(month, firstDayStored(month, began), Number(latest.slice(8)));
  return latest >= today ? { note: `${days}, today not complete`, partialDay: today } : { note: `${days}, the month is not over` };
}

/**
 * This month against the one before. While the month is still running, only its full days are compared, against the same days of the
 * month before, so that a part month is never read as a drop. When the stored figures begin part way through the month before, only the
 * days both months have are compared, and nothing when less than half of it is there. Undefined when either side has no figures.
 */
export function compareMonths(month: string, daily: DailyRow[], earlier: DailyRow[], today?: string, began?: string | null, late: ReadonlySet<string> = new Set()): Comparison | undefined {
  const last = monthBefore(month);
  const from = firstDayStored(last, began);
  if (from > HALF_A_MONTH) return undefined;
  const running = today?.slice(0, 7) === month;
  let through = running ? Number(today.slice(8)) - 1 : 31;
  if (from > 1) through = Math.min(through, daysIn(last), daysIn(month));
  const dayOf = (r: DailyRow): number => Number(r.date.slice(8));
  const kept = (r: DailyRow): boolean => dayOf(r) >= from && dayOf(r) <= through;
  const current = daily.filter(kept);
  const previous = earlier.filter((r) => kept(r) && !late.has(r.metricKey));
  const left = [...new Set(current.filter((r) => late.has(r.metricKey)).map((r) => r.label))].sort();
  // with nothing left to compare there is still why to be said
  if (current.length === 0 || (previous.length === 0 && left.length === 0)) return undefined;
  const before = monthName(last);
  const first = through === 1 ? "the first day" : `the first ${through} days`;
  return {
    against: from > 1 ? `${spanWords(last, from, through)}, when the stored figures begin` : running ? `${first} of ${before}` : before,
    current: computeTotals(current),
    previous: computeTotals(previous),
    ...(running || from > 1 ? { days: spanWords(month, from, through) } : {}),
    ...(from > 1 ? { why: "history" as const } : {}),
    ...(left.length ? { unread: `No change is shown for ${left.join(", ")}: an account reporting them was not read for all of ${before}.` } : {}),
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
  const began = await readBegan(trx);
  if (daily.length === 0) throw new NoDataError(month, began);
  const last = monthBefore(month);
  const late = await readLate(trx, month, `${last}-${String(firstDayStored(last, began)).padStart(2, "0")}`);
  const comparison = compareMonths(month, daily, await readDaily(trx, last), today, began, late);
  const unfinished = unfinishedMonth(month, daily, today, began);
  const from = firstDayStored(month, began);
  const partial = from > 1 && began ? `${spanWords(month, from, today?.startsWith(month) ? Number(today.slice(8)) : daysIn(month))} only: the stored figures begin on ${dayWords(began)}` : undefined;
  return { tenantName: tenant.name, tenantSlug: tenant.slug, month, daily, totals: computeTotals(daily), ...(comparison ? { comparison } : {}), ...(unfinished ? { unfinished } : {}), ...(partial ? { partial } : {}) };
}

/** The first day any exported figure is stored for, or null when there is none. */
async function readBegan(trx: TenantTx): Promise<string | null> {
  const found = await trx
    .selectFrom("metric_snapshot as s")
    .innerJoin("metric as m", "m.key", "s.metric_key")
    .select(sql<string | null>`to_char(min(s.observed_on), 'YYYY-MM-DD')`.as("first"))
    .where("m.kind", "=", "delta").where("m.unit", "in", [...EXPORT_UNITS])
    .executeTakeFirst();
  return found?.first ?? null;
}

/**
 * The figures of `month` that come from an account read only from some days after `from` on: a month before compared with them would hold part of
 * that account. An account is read from the first day it has a figure for or a successful sync asked about.
 */
async function readLate(trx: TenantTx, month: string, from: string): Promise<ReadonlySet<string>> {
  const { start, end } = monthBounds(month);
  const found = await sql<{ metricKey: string }>`
    with read_from as (
      select s.connection_id, least(min(s.observed_on), (select min(r.window_start) from sync_run r where r.connection_id = s.connection_id and r.status in ('succeeded', 'partial'))) as first
      from metric_snapshot s group by s.connection_id)
    select distinct s.metric_key as "metricKey" from metric_snapshot s join read_from f on f.connection_id = s.connection_id
    where s.observed_on >= ${start} and s.observed_on < ${end} and f.first > ${from}::date + ${LATE_START_DAYS}::int
  `.execute(trx);
  return new Set(found.rows.map((r) => r.metricKey));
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
      unit: r.unit as Unit,
      currency: r.currency,
      value: BigInt(r.value),
    })),
  );
}
