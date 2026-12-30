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

/** True once the key's last day (YYYY-MM-DD) is over, by the server's clock in UTC. */
export function expired(stopsOn: string | null | undefined, now: Date = new Date()): boolean {
  return Boolean(stopsOn) && now.toISOString().slice(0, 10) > (stopsOn as string);
}
