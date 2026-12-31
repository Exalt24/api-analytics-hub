/**
 * The one place the page moves the focus from code.
 *
 * Whatever holds the focus is pressed by the next Enter or Space, and that key is often meant for the page: a double press, or Space to read
 * on. So after an action the focus goes to the words that say what happened, never onto a button: the button beside them is one Tab away. A
 * button given here hands the focus to what it stands in. `harmless` is for a button whose second press loses nothing, said where it is called.
 * `still` leaves the page where it is scrolled.
 */
// COPY-OK: a selector in code, not screen text
const ACTS = 'button, a[href], summary, input[type="button"], input[type="submit"], input[type="reset"]';

/** Shut a two press box once it has done its work, leaving a keyboard that was inside it on its name. */
export function shut(box: HTMLDetailsElement): void {
  const inside = box.contains(document.activeElement);
  box.open = false;
  if (inside) focusOn(box.querySelector("summary"));
}

export function focusOn(target: HTMLElement | null | undefined, harmless = false, still = false): void {
  if (!target) return;
  const words = harmless || !target.matches(ACTS) ? target : (target.parentElement ?? target);
  // COPY-OK: a selector in code, not screen text
  if (!words.matches(`${ACTS}, input, select, textarea, [tabindex]`)) words.tabIndex = -1;
  words.focus(still ? { preventScroll: true } : undefined);
  // the first column of a wide table says which row this is: a table left scrolled sideways would cut it off
  const wide = words.matches("tr > :first-child") ? words.closest(".table-wrap") : null;
  if (wide) wide.scrollLeft = 0;
}

/** Holds the form box that has the focus where it is on the screen, when what arrives above it would push it out of view. */
export function holdPlace(): () => void {
  const held = typeof document === "undefined" ? null : document.activeElement;
  if (!(held instanceof HTMLElement) || !held.closest("form")) return () => undefined;
  const at = held.getBoundingClientRect().top;
  return () => {
    requestAnimationFrame(() => {
      if (!held.isConnected || document.activeElement !== held) return;
      const moved = held.getBoundingClientRect().top - at;
      if (moved) window.scrollBy(0, moved);
    });
  };
}
