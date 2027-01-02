/**
 * The data one export is built from: a tenant's stored daily snapshots for one month
 * and the totals computed from them. Every number in the CSV, the workbook, the PDF
 * and the summary comes from this object, so the three formats cannot disagree.
 */
import { sql } from "kysely";
import type { TenantTx } from "@/lib/server/db";
import { HALF_A_MONTH, dayWords, daysIn, firstDayStored, lateWords, listWords, neverReadWords, spanWords } from "@/lib/history";
import { mayReadMonth } from "@/lib/key-limits";
import { SALES_PLATFORMS } from "@/lib/platforms";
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

export { lateWords };

/** A month that is still running. `partialDay` is today, when figures for it are already stored. */
export type Unfinished = { note: string; partialDay?: string };

export type ReportData = {
  tenantName: string;
  /** The account's short name, which the file is named after. */
  tenantSlug?: string;
  comparison?: Comparison;
  unfinished?: Unfinished;
  /** Set when the month holds only some of its days: the stored figures began in it, or the store has not been read in full since a day in it. */
  partial?: string;
  /** The first day holding figures that was not read in full. */
  unreadFrom?: string;
  /** A sentence naming the figures of an account read only from part way through the month. */
  late?: string;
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
    /** True when the account has no store connected at all. */
    readonly noStore = false,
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
export function compareMonths(
  month: string,
  daily: DailyRow[],
  earlier: DailyRow[],
  today?: string,
  began?: string | null,
  /** The figures an account was not read for all of the month before, with the accounts' names. */
  late: ReadonlyMap<string, readonly string[]> = new Map(),
  readThrough = 31,
  /** The stores `began` is the first day of, when it is later than the first day anything is stored. */
  whose: readonly string[] = [],
): Comparison | undefined {
  const last = monthBefore(month);
  const from = firstDayStored(last, began);
  if (from > HALF_A_MONTH) return undefined;
  const running = today?.slice(0, 7) === month;
  let through = running ? Number(today.slice(8)) - 1 : 31;
  // days the store was not read in full are no days to compare: a lapsed connection would read as a fall in sales
  const cut = readThrough < Math.min(through, daysIn(month));
  if (cut) through = readThrough;
  if (from > 1 || cut) through = Math.min(through, daysIn(last), daysIn(month));
  if (through < from) return undefined;
  const dayOf = (r: DailyRow): number => Number(r.date.slice(8));
  const kept = (r: DailyRow): boolean => dayOf(r) >= from && dayOf(r) <= through;
  const current = daily.filter(kept);
  const previous = earlier.filter((r) => kept(r) && !late.has(r.metricKey));
  const left = [...new Set(current.filter((r) => late.has(r.metricKey)).map((r) => r.label))].sort();
  // with nothing left to compare there is still why to be said
  if (current.length === 0 || (previous.length === 0 && left.length === 0)) return undefined;
  const before = monthName(last);
  const accounts = [...new Set(current.filter((r) => late.has(r.metricKey)).flatMap((r) => late.get(r.metricKey) ?? []))].sort();
  const notRead = accounts.length ? `${listWords(accounts)} ${accounts.length === 1 ? "was" : "were"}` : "an account reporting them was";
  const begin = whose.length ? `the figures of ${listWords(whose)} begin` : "the stored figures begin";
  const first = through === 1 ? "the first day" : `the first ${through} days`;
  return {
    against: from > 1 ? `${spanWords(last, from, through)}, when ${begin}` : cut ? spanWords(last, from, through) : running ? `${first} of ${before}` : before,
    current: computeTotals(current),
    previous: computeTotals(previous),
    ...(running || from > 1 || cut ? { days: spanWords(month, from, through) } : {}),
    ...(from > 1 || cut ? { why: "history" as const } : {}),
    ...(left.length ? { unread: `No change is shown for ${left.join(", ")}: ${notRead} not read for all of ${before}.` } : {}),
  };
}

/**
 * Read one month for the tenant `trx` is scoped to. There is no tenant filter in the
 * query: `trx` came from `withTenant`, so row level security returns only that
 * tenant's rows, and `tenant` returns only that tenant's own row.
 */
export async function readMonthlySnapshot(trx: TenantTx, month: string, today?: string, reportsFrom?: string | null): Promise<ReportData> {
  const tenant = await trx.selectFrom("tenant").select(["name", "slug"]).executeTakeFirst();
  if (!tenant) throw new Error("tenant not visible to this transaction");
  const daily = await readDaily(trx, month);
  const began = await readBegan(trx);
  if (daily.length === 0) throw new NoDataError(month, began, !(await hasStore(trx)));
  const last = monthBefore(month);
  // a store that began a few days into the month before is compared over the days every store has, as the dashboard compares it
  const store = await readStoreFrom(trx, month);
  const short = store !== null && began !== null && store.first > began && !store.first.startsWith(month) && firstDayStored(last, store.first) <= HALF_A_MONTH;
  const comparedFrom = short ? store.first : began;
  const late = await readLate(trx, month, `${last}-${String(firstDayStored(last, comparedFrom)).padStart(2, "0")}`);
  const { until, names: stopped } = await readUntil(trx, month);
  const through = readThroughDay(month, until);
  const gone = await readGoneNote(trx, month, today);
  // a store that stops inside one of the two months is in one and not the other, so no change is said across it
  // a key held to a later month is given no change against an earlier one, since that month could be worked out from it
  const comparison = gone || !mayReadMonth(reportsFrom, last) ? undefined : compareMonths(month, daily, await readDaily(trx, last), today, comparedFrom, late, through, short ? store.names : []);
  const unfinished = unfinishedMonth(month, daily, today, began);
  const latest = daily.reduce((max, r) => (r.date > max ? r.date : max), daily[0].date);
  const partial = partMonth(month, today, began, until, latest, stopped);
  const lateNote = [await readNeverReadNote(trx), gone, await readLateNote(trx, month, began)].filter(Boolean).join(" ");
  return {
    tenantName: tenant.name, tenantSlug: tenant.slug, month, daily, totals: computeTotals(daily),
    ...(comparison ? { comparison } : {}), ...(unfinished ? { unfinished } : {}), ...(partial ? { partial } : {}), ...(lateNote ? { late: lateNote } : {}),
    ...(until !== null && until <= latest ? { unreadFrom: until } : {}),
  };
}

/** The last day of `month` the stores were read in full, 0 when none of it was. `until` is the first day not read; null when no sync says. */
export function readThroughDay(month: string, until: string | null): number {
  if (until === null || until.slice(0, 7) > month) return daysIn(month);
  return until.slice(0, 7) < month ? 0 : Number(until.slice(8)) - 1;
}

/**
 * Which days the month holds, when not all of those that have passed. `latest` is the last date of the month holding a figure: a day past the last
 * read in full is still in the rows and the totals, so it is named as held and not complete.
 */
export function partMonth(month: string, today: string | undefined, began: string | null | undefined, until: string | null, latest?: string | null, names: readonly string[] = []): string | undefined {
  const running = today?.slice(0, 7) === month;
  const passed = running ? Number(today.slice(8)) - 1 : daysIn(month);
  const from = firstDayStored(month, began);
  const full = readThroughDay(month, until);
  const stopped = until !== null && full < passed;
  if (from <= 1 && !stopped) return undefined;
  const lastRead = stopped ? dayWords(new Date(Date.parse(`${until}T00:00:00Z`) - 86_400_000).toISOString().slice(0, 10)) : "";
  const notRead = `${names.length ? listWords(names) : "the store"} ${names.length > 1 ? "have" : "has"} not been read in full after ${lastRead}`;
  // the running month's today has its own words (`unfinishedMonth`)
  const held = stopped && latest ? Math.min(Number(latest.slice(8)), running ? Number(today.slice(8)) - 1 : daysIn(month)) : 0;
  if (stopped && full < from && held < from) return `no sales figures: ${notRead}`;
  const why = [from > 1 && began ? `the stored figures begin on ${dayWords(began)}` : "", stopped ? notRead : ""];
  const reasons = why.filter(Boolean).join(", and ");
  if (held > full) {
    const all = spanWords(month, from, held);
    const open = spanWords(month, Math.max(full + 1, from), held);
    return `${all}${from > 1 ? " only" : ""}${all === open ? "," : `, with ${open}`} not complete: ${reasons}`;
  }
  return `${spanWords(month, from, stopped ? full : running ? Number(today.slice(8)) : daysIn(month))} only: ${reasons}`;
}

async function hasStore(trx: TenantTx): Promise<boolean> {
  const found = await sql<{ one: number }>`select 1 as one from platform_connection where platform in (${sql.join(SALES_PLATFORMS)}) and status <> 'revoked' limit 1`.execute(trx);
  return found.rows.length > 0;
}

/**
 * The latest of the stores' first days with a figure, before the end of `month`, as the dashboard works it out (app/api/main.py): before it at least one
 * store is missing from the totals. `names` are the stores that begin on it, and empty when there is only one store to speak of.
 */
async function readStoreFrom(trx: TenantTx, month: string): Promise<{ first: string; names: string[] } | null> {
  const { end } = monthBounds(month);
  const found = await sql<{ label: string; first: string }>`
    select coalesce(c.display_name, c.external_account) as label, to_char(min(m.observed_on), 'YYYY-MM-DD') as first
    from metric_snapshot m join platform_connection c on c.id = m.connection_id
    where c.platform in (${sql.join(SALES_PLATFORMS)}) group by c.id having min(m.observed_on) < ${end}::date order by 1
  `.execute(trx);
  const first = found.rows.map((r) => r.first).sort().at(-1);
  if (first === undefined) return null;
  return { first, names: found.rows.length > 1 ? found.rows.filter((r) => r.first === first).map((r) => r.label) : [] };
}

/**
 * The first day not read in full from every store, as the dashboard works it out (app/api/main.py): a day is read in full by a successful sync made
 * after it. A disconnected store counts only when none is connected: beside one that is, readGoneNote says where its sales end. Null when no store has been
 * synced. `names` are the stores not read from that day, when there is more than one store.
 */
async function readUntil(trx: TenantTx, month: string): Promise<{ until: string | null; names: string[] }> {
  const { start } = monthBounds(month);
  const found = await sql<{ label: string; until: string }>`
    select label, to_char(until, 'YYYY-MM-DD') as until from (
      select coalesce(c.display_name, c.external_account) as label, max(least(r.finished_at::date, r.window_end + 1)) as until, c.status <> 'revoked' as connected
      from sync_run r join platform_connection c on c.id = r.connection_id
      where r.status in ('succeeded', 'partial') and c.platform in (${sql.join(SALES_PLATFORMS)})
      group by c.id having c.status <> 'revoked' or max(r.finished_at)::date > ${start}::date) stores
    where connected or not exists (select 1 from platform_connection where platform in (${sql.join(SALES_PLATFORMS)}) and status <> 'revoked')
    order by 1
  `.execute(trx);
  const until = found.rows.map((r) => r.until).sort()[0] ?? null;
  return { until, names: found.rows.length > 1 ? found.rows.filter((r) => r.until === until).map((r) => r.label) : [] };
}

/** The connected stores never read at all, which every total here leaves out. The dashboard says the same (app/api/main.py). */
async function readNeverReadNote(trx: TenantTx): Promise<string | undefined> {
  const found = await sql<{ label: string }>`
    select coalesce(c.display_name, c.external_account) as label from platform_connection c
    where c.platform in (${sql.join(SALES_PLATFORMS)}) and c.status <> 'revoked'
      and not exists (select 1 from sync_run r where r.connection_id = c.id and r.status in ('succeeded', 'partial'))
      and not exists (select 1 from metric_snapshot m where m.connection_id = c.id)
    order by 1
  `.execute(trx);
  return found.rows.length ? neverReadWords(found.rows.map((r) => r.label)) : undefined;
}

/** The disconnected stores whose sales end inside `month` or the month before it, when another store is connected. */
async function readGoneNote(trx: TenantTx, month: string, today?: string): Promise<string | undefined> {
  const { end } = monthBounds(month);
  const before = monthBounds(monthBefore(month)).start;
  const found = await sql<{ label: string; last: string }>`
    select coalesce(c.display_name, c.external_account) as label, to_char(max(least(r.finished_at::date, r.window_end + 1)) - 1, 'YYYY-MM-DD') as last
    from sync_run r join platform_connection c on c.id = r.connection_id
    where r.status in ('succeeded', 'partial') and c.platform in (${sql.join(SALES_PLATFORMS)}) and c.status = 'revoked'
      and exists (select 1 from platform_connection where platform in (${sql.join(SALES_PLATFORMS)}) and status <> 'revoked')
      and exists (select 1 from metric_snapshot m where m.connection_id = c.id and m.observed_on >= ${before}::date and m.value_numeric <> 0)
    group by c.id having max(least(r.finished_at::date, r.window_end + 1)) - 1 >= ${before}::date
      and max(least(r.finished_at::date, r.window_end + 1)) - 1 < least(${end}::date, coalesce(${today ?? null}::date, current_date)) - 1
    order by 1
  `.execute(trx);
  const said = found.rows.map((r) => `${r.label} is disconnected, so its sales are here to ${dayWords(r.last)} only, and no change from the month before is shown.`);
  return said.length ? said.join(" ") : undefined;
}

/** The figures of `month` that an account read only from part way through it feeds: their totals do not hold the whole month. */
async function readLateNote(trx: TenantTx, month: string, began: string | null): Promise<string | undefined> {
  const { start, end } = monthBounds(month);
  const found = await sql<{ label: string; first: string; account: string }>`
    with read_from as (
      select s.connection_id, least(min(s.observed_on), (select min(r.window_start) from sync_run r where r.connection_id = s.connection_id and r.status in ('succeeded', 'partial'))) as first
      from metric_snapshot s group by s.connection_id)
    select distinct m.label as label, to_char(f.first, 'YYYY-MM-DD') as first, coalesce(c.display_name, c.external_account) as account from metric_snapshot s
    join read_from f on f.connection_id = s.connection_id join metric m on m.key = s.metric_key join platform_connection c on c.id = s.connection_id
    where s.observed_on >= ${start} and s.observed_on < ${end} and m.kind = 'delta' and m.unit in (${sql.join([...EXPORT_UNITS])})
    order by 1, 3
  `.execute(trx);
  const rows = [...new Set(found.rows.map((r) => r.label))].map((label) => {
    const first = found.rows.filter((r) => r.label === label).map((r) => r.first).sort().at(-1)!;
    return { label, first, accounts: found.rows.filter((r) => r.label === label && r.first === first).map((r) => r.account) };
  });
  // what begins with the stored figures themselves is said by the part month line
  return lateWords(rows.filter((r) => r.first > start && (began === null || r.first > began)).sort((a, b) => a.first.localeCompare(b.first) || a.label.localeCompare(b.label)));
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
async function readLate(trx: TenantTx, month: string, from: string): Promise<ReadonlyMap<string, readonly string[]>> {
  const { start, end } = monthBounds(month);
  const found = await sql<{ metricKey: string; account: string }>`
    with read_from as (
      select s.connection_id, least(min(s.observed_on), (select min(r.window_start) from sync_run r where r.connection_id = s.connection_id and r.status in ('succeeded', 'partial'))) as first
      from metric_snapshot s group by s.connection_id)
    select distinct s.metric_key as "metricKey", coalesce(c.display_name, c.external_account) as account from metric_snapshot s
    join read_from f on f.connection_id = s.connection_id join platform_connection c on c.id = s.connection_id
    where s.observed_on >= ${start} and s.observed_on < ${end} and f.first > ${from}::date
    order by 1, 2
  `.execute(trx);
  const late = new Map<string, string[]>();
  for (const r of found.rows) late.set(r.metricKey, [...(late.get(r.metricKey) ?? []), r.account]);
  return late;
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
