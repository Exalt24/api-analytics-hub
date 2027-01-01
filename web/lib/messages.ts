/** Words shared by the pages. */

/** A refusal of the key gets the way forward beside it; every other message already says what to do. */
export function withFix(message: string): string {
  return /api key/i.test(message) && /invalid|revoked|missing|not accepted/i.test(message) ? `${message.replace(/\.$/, "")}. Sign out above, then enter your key again.` : message;
}

/** A record's own words, short enough to name a button by. */
export function shortWords(text: string | null, none: string): string {
  const words = (text ?? "").replace(/\s+/g, " ").trim();
  if (!words) return none;
  return words.length > 60 ? `${words.slice(0, 59).trimEnd()}…` : words;
}

/** `1 line`, `2 lines`. */
export function plural(count: number, one: string, many: string = `${one}s`): string {
  return `${count} ${count === 1 ? one : many}`;
}

/** A time from a server (ISO 8601) as a person reads it: `2026-12-30 14:05 UTC`. Anything else is shown as it came. */
/** The full stop after a name in a sentence: none when the name ends in one already, as "Co." does. */
export const stopAfter = (name: string) => (name.endsWith(".") ? "" : ".");

export function utcStamp(iso: string): string {
  const at = new Date(iso);
  return Number.isNaN(at.getTime()) ? iso : `${at.toISOString().slice(0, 16).replace("T", " ")} UTC`;
}

/** A moment as its month and day on the reader's own clock, "Jan 3". What is no date is given back as it is. */
/** A moment on the reader's own clock, with the zone, so that it means the same when copied to a colleague. */
export function moment(value: string): string {
  const at = new Date(value);
  if (Number.isNaN(at.getTime())) return value;
  return new Intl.DateTimeFormat("en-US", { year: "numeric", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", timeZoneName: "short" }).format(at);
}

export function shortDay(at: string): string {
  const day = new Date(at);
  return Number.isNaN(day.getTime()) ? at : new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric" }).format(day);
}

/** A date or time box filled in only in part reads as empty, so a form asks the box itself (validity.badInput) before it sends. */
export const UNFINISHED_TIME = "Finish the date and time, or clear it.";
export const UNFINISHED_DATE = "Finish the date, or clear it.";
