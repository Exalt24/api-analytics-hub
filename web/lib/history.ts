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
export function spanWords(month: string, from: number, through: number): string {
  const word = monthName(month).split(" ")[0];
  return through <= from ? `${from} ${word}` : `${from} to ${through} ${word}`;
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
