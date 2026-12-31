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

/**
 * A control reached by the keyboard inside a sideways-scrolling table is shown whole: the browser leaves one that is partly in view where it is.
 * A column pinned at the left covers what is under it, so the control is brought out from under that too.
 */
export function showWhole(target: Element): void {
  const wide = target.closest<HTMLElement>(".table-wrap");
  if (!wide || wide === target) return;
  const box = wide.getBoundingClientRect();
  const first = target.closest("tr")?.firstElementChild;
  const left = first && !first.contains(target) && getComputedStyle(first).position === "sticky" ? first.getBoundingClientRect().right : box.left;
  // in an open two press box the sentence that says what the press does is shown with its button, when the two fit
  const asked = target.closest("details.ask[open]")?.getBoundingClientRect();
  const at = asked && asked.width <= box.right - left ? asked : target.getBoundingClientRect();
  if (at.left < left) wide.scrollLeft -= left - at.left + 4;
  else if (at.right > box.right) wide.scrollLeft += Math.min(at.right - box.right + 4, at.left - left);
}

/** The first answer drawn in or after `form`, which is where a press on it is answered. */
function answerTo(form: Element): Element | undefined {
  const after = Node.DOCUMENT_POSITION_FOLLOWING | Node.DOCUMENT_POSITION_CONTAINED_BY;
  return [...document.querySelectorAll(".ok-note, .error")].find((el) => form.compareDocumentPosition(el) & after);
}

/**
 * Holds the form box that has the focus where it is on the screen, when what arrives above it would push it out of view; and brings the answer
 * drawn below the window into view, as far as the box stays on screen.
 */
export function holdPlace(): () => void {
  const held = typeof document === "undefined" ? null : document.activeElement;
  const form = held instanceof HTMLElement ? held.closest("form") : null;
  if (!(held instanceof HTMLElement) || !form) return () => undefined;
  const at = held.getBoundingClientRect().top;
  return () => {
    requestAnimationFrame(() => {
      if (held.isConnected && document.activeElement === held) {
        const moved = held.getBoundingClientRect().top - at;
        if (moved) window.scrollBy(0, moved);
      }
      // a refusal may have moved the person to another box of the same form
      const box = document.activeElement;
      const answer = form.isConnected && box instanceof HTMLElement && form.contains(box) ? answerTo(form) : undefined;
      if (!answer || !(box instanceof HTMLElement)) return;
      const under = answer.getBoundingClientRect().bottom + 8 - window.innerHeight;
      const room = box.getBoundingClientRect().top - 8;
      if (under > 0 && room > 0) window.scrollBy(0, Math.min(under, room));
    });
  };
}
