/** A key or token pasted out of chat or email can carry characters nobody can see, which `trim()` leaves in. Every box that takes one cleans it the same way. */
export function cleanKey(raw: string): string {
  return raw.replace(/[\u00AD\u200B-\u200D\u2060\uFEFF]/g, "").trim();
}
