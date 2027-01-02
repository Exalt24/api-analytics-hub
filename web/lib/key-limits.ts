/**
 * What one access key may do beyond its role, held by the web server as app/access_rules.py holds it for the Python API: an end date, no file
 * downloads, and reports only from a month on. The refusals are worded the same, and a page shows the same words where it leaves a button out.
 * No server code is imported, so a page may use it.
 */
export const DOWNLOADS_OFF = "Downloads are off for this key.";
export const LATER_MONTH = "This key sees reports from a later month.";

/** True when the month (YYYY-MM) is not before the key's first. */
export function mayReadMonth(reportsFrom: string | null | undefined, month: string): boolean {
  return !reportsFrom || month >= reportsFrom;
}

/** The date (YYYY-MM-DD) it is now in a time zone; in UTC when none is named or the name is unknown. */
function today(zone: string | null | undefined, now: Date): string {
  try {
    const parts = new Intl.DateTimeFormat("en-US", { timeZone: zone || "UTC", year: "numeric", month: "2-digit", day: "2-digit" }).formatToParts(now);
    const part = (type: string) => parts.find((p) => p.type === type)?.value;
    return `${part("year")}-${part("month")}-${part("day")}`;
  } catch {
    return now.toISOString().slice(0, 10);
  }
}

/** True once the key's last day (YYYY-MM-DD) is over where it was chosen (`zone`; UTC for a key made without one). */
export function expired(stopsOn: string | null | undefined, now: Date = new Date(), zone?: string | null): boolean {
  return Boolean(stopsOn) && today(zone, now) > (stopsOn as string);
}
