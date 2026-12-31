/** The day a receipt's printed date names, as yyyy-mm-dd, or "" when it cannot be told. */

const MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"];
/** Where a date written in figures puts the month first. Elsewhere the day comes first. */
const MONTH_FIRST = new Set(["USD", "PHP", ""]);

function day(year: number, month: number, date: number): string {
  const full = year < 100 ? 2000 + year : year;
  const at = new Date(Date.UTC(full, month - 1, date));
  return at.getUTCMonth() === month - 1 && at.getUTCDate() === date ? at.toISOString().slice(0, 10) : "";
}

export function isoDay(printed: string | null | undefined, currency: string | null | undefined): string {
  const text = String(printed ?? "").trim().toLowerCase();
  let m = /^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})/.exec(text);
  if (m) return day(Number(m[1]), Number(m[2]), Number(m[3]));
  m = /^(\d{1,2})[-/.](\d{1,2})[-/.](\d{2}|\d{4})\b/.exec(text);
  if (m) {
    const [a, b, year] = [Number(m[1]), Number(m[2]), Number(m[3])];
    const monthFirst = b > 12 || (a <= 12 && MONTH_FIRST.has(currency ?? ""));
    return monthFirst ? day(year, a, b) : day(year, b, a);
  }
  const named = (name: string) => MONTHS.indexOf(name.slice(0, 3)) + 1;
  m = /^([a-z]{3,9})\.? (\d{1,2})(?:st|nd|rd|th)?,? (\d{2}|\d{4})\b/.exec(text);
  if (m && named(m[1])) return day(Number(m[3]), named(m[1]), Number(m[2]));
  m = /^(\d{1,2})(?:st|nd|rd|th)?[ -]([a-z]{3,9})\.?,?[ -](\d{2}|\d{4})\b/.exec(text);
  if (m && named(m[2])) return day(Number(m[3]), named(m[2]), Number(m[1]));
  return "";
}
