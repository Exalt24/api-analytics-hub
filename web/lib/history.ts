/**
 * The day the stored figures begin, and what follows from it: a month that began part way through holds only some of its days, so it is named by
 * them, and is compared with another month only over the days both have.
 */
import { monthName } from "@/lib/report/format";

/** A comparison is not made when the figures begin after this day of the earlier month: less than half of it would be left. */
export const HALF_A_MONTH = 15;

/** A sync reaches this many days back, today included (app/api/main.py). */
export const SYNC_MAX_DAYS = 90;

export function daysIn(month: string): number {
  return new Date(Date.UTC(Number(month.slice(0, 4)), Number(month.slice(5, 7)), 0)).getUTCDate();
}

/** The first day of `month` with stored figures: later than the 1st only in the month they begin in. */
export function firstDayStored(month: string, began: string | null | undefined): number {
  return began?.startsWith(month) ? Number(began.slice(8)) : 1;
}

/** "2 to 30 September", or "2 September" for one day. */
export function rangeWords(first: string, last: string): string {
  if (first.slice(0, 7) === last.slice(0, 7)) return spanWords(first.slice(0, 7), Number(first.slice(8)), Number(last.slice(8)));
  return `${dayWords(first)} to ${dayWords(last)}`;
}

/** Days `from` to `through` of a month: "2 to 30 September". */
export function spanWords(month: string, from: number, through: number): string {
  const word = monthName(month).split(" ")[0];
  return through <= from ? `${from} ${word}` : `${from} to ${through} ${word}`;
}

/** "A", "A and B", "A, B and C". */
/** What is said of stores connected and never read, beside figures that therefore leave them out. */
export function neverReadWords(names: readonly string[]): string {
  const one = names.length === 1;
  return `${listWords(names)} ${one ? "is" : "are"} connected but ${one ? "has" : "have"} not been read yet, so these figures do not include ${one ? "it" : "them"}.`;
}

export function listWords(names: readonly string[]): string {
  return names.length < 2 ? (names[0] ?? "") : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}

/** One sentence for each day and set of accounts that figures begin with, naming the figures and the accounts. */
export function lateWords(rows: ReadonlyArray<{ label: string; first: string; accounts?: readonly string[] }>): string | undefined {
  const byDay = new Map<string, { first: string; accounts: readonly string[]; labels: string[] }>();
  for (const r of rows) {
    const accounts = r.accounts ?? [];
    const key = `${r.first}|${accounts.join("|")}`;
    const held = byDay.get(key) ?? { first: r.first, accounts, labels: [] };
    held.labels.push(r.label);
    byDay.set(key, held);
  }
  const said = [...byDay.values()].map(({ first, accounts, labels }) => {
    const whose = accounts.length ? listWords(accounts) : `an account reporting ${labels.length === 1 ? "it" : "them"}`;
    return `${listWords(labels)} ${labels.length === 1 ? "is" : "are"} not whole before ${dayWords(first)}: ${whose} ${accounts.length > 1 ? "are" : "is"} read from that day.`;
  });
  return said.length ? said.join(" ") : undefined;
}

/** "2 September 2026" of "2026-09-02". */
export function dayWords(date: string): string {
  return `${Number(date.slice(8))} ${monthName(date.slice(0, 7))}`;
}

/** The days a sync has to reach back to bring in `month`, as far as it can. */
export function syncReach(month: string, today: string | null | undefined): number {
  const now = Date.parse(`${today ?? new Date().toISOString().slice(0, 10)}T00:00:00Z`);
  const days = Math.round((now - Date.parse(`${month}-01T00:00:00Z`)) / 86_400_000) + 1;
  return Math.min(Math.max(days, 1), SYNC_MAX_DAYS);
}

/** The twelve months up to the one `now` falls in, newest first. */
export function lastMonths(now: Date): string[] {
  return Array.from({ length: 12 }, (_, i) => new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth() - i, 1)).toISOString().slice(0, 7));
}
