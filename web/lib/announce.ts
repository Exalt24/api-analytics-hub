/**
 * One live region that is on every page from the start (app/layout.tsx), and the way to say something in it.
 *
 * A screen reader hears words that arrive in a region already on the page. An element that is created together with its words
 * (a "Saved" box, a waiting line, a note about a refused key) is often not read at all, so those say their words here.
 */
export const ANNOUNCER_ID = "announcer";

let timer: ReturnType<typeof setTimeout> | undefined;

/** Says the words. What it returns takes them back, for something that left the page before they were said. */
export function announce(message: string): () => void {
  if (typeof document === "undefined") return () => undefined;
  let region = document.getElementById(ANNOUNCER_ID);
  if (!region) {
    region = document.createElement("div");
    region.id = ANNOUNCER_ID;
    region.className = "announcer";
    region.setAttribute("aria-live", "polite");
    region.setAttribute("aria-atomic", "true");
    document.body.appendChild(region);
  }
  const target = region;
  // emptied first and filled a moment later, so the same words said twice are heard twice
  target.textContent = "";
  clearTimeout(timer);
  const mine = setTimeout(() => {
    target.textContent = message;
  }, 50);
  timer = mine;
  return () => clearTimeout(mine);
}
