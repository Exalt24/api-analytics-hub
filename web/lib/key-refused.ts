/** Said on the window when the server refuses a key on some request, so that the key bar asks about it again (lib/account.ts). */
export const KEY_REFUSED = "key-refused";

export function keyRefused(): void {
  if (typeof window !== "undefined") window.dispatchEvent(new Event(KEY_REFUSED));
}
