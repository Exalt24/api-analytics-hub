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

/** Set once the person has moved the page themselves since their last press: it is then left where they put it. */
let wandered = false;
const PAGES = new Set(["PageUp", "PageDown"]);
const STEPS = new Set(["Home", "End", "ArrowUp", "ArrowDown", " "]);
if (typeof window !== "undefined") {
  const went = () => void (wandered = true);
  window.addEventListener("wheel", went, { capture: true, passive: true });
  window.addEventListener("touchmove", went, { capture: true, passive: true });
  window.addEventListener(
    "keydown",
    (event) => {
      const on = event.target instanceof Element ? event.target : null;
      // Enter is a new press also where it sends neither a click nor a submit (a box that acts on it); in a text area it is a new line
      if (event.key === "Enter" && !on?.matches("textarea")) wandered = false;
      // in a box the other keys move the caret, and on a button Space presses it: neither moves the page
      if (PAGES.has(event.key) || (STEPS.has(event.key) && !on?.matches("input, textarea, select") && !(event.key === " " && on?.matches(ACTS)))) went();
    },
    true,
  );
  // the next press starts afresh; the click that hands a finished file to the browser is the page's own, not a press
  const pressed = (event: Event) => {
    if (!(event.target instanceof HTMLAnchorElement && event.target.download)) wandered = false;
  };
  window.addEventListener("click", pressed, true);
  window.addEventListener("submit", pressed, true);
}

/** Whether the person has moved the page themselves since their last press. */
export const moved = (): boolean => wandered;

/** Brings words just drawn into view, unless the person has moved the page since their press. */
export function intoView(element: Element | null | undefined): void {
  if (wandered) return;
  element?.scrollIntoView?.({ block: "nearest" });
  // room kept at the bottom for a saved message elsewhere on the page can push the box being answered off the top of a short window
  const held = typeof document === "undefined" ? null : document.activeElement;
  if (element && held instanceof HTMLElement && held.matches("input, select, textarea") && held.getBoundingClientRect().top < 0) held.scrollIntoView?.({ block: "nearest" });
}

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
  words.focus(still || wandered ? { preventScroll: true } : undefined);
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

/** Where a press is answered in words. A table cell that reads "failed" is a figure, not an answer. */
const SAID = '.ok-note, .answered, .error, [role="alert"], p.bad, span.bad';

/**
 * What this press drew or changed, in or after `form`; else what the form itself says. An answer left standing elsewhere on the page is
 * another press's.
 */
function answerTo(form: Element, before: ReadonlyMap<Element, string | null>): Element | undefined {
  const after = Node.DOCUMENT_POSITION_FOLLOWING | Node.DOCUMENT_POSITION_CONTAINED_BY;
  const here = [...document.querySelectorAll(SAID)].filter((el) => form.compareDocumentPosition(el) & after);
  return here.find((el) => before.get(el) !== el.textContent) ?? here.find((el) => form.contains(el));
}

/**
 * Holds the form box that has the focus where it is on the screen, when what arrives above it would push it out of view; and brings the answer
 * drawn below the window into view, as far as the box stays on screen. Neither is done once the person has moved the page themselves.
 */
/** How long after a press's work each redraw is still settled: a slow machine draws what the work brought after the work is over. */
export const REDRAW_MS = 1000;
let watching: MutationObserver | undefined;

export function holdPlace(): () => void {
  const held = typeof document === "undefined" ? null : document.activeElement;
  const form = held instanceof HTMLElement ? held.closest("form") : null;
  watching?.disconnect();
  if (!(held instanceof HTMLElement) || !form) return () => undefined;
  let at = held.getBoundingClientRect().top;
  const before = new Map([...document.querySelectorAll(SAID)].map((el) => [el, el.textContent]));
  /** Settles what is drawn now, and says whether the press's answer is part of it. */
  const settle = (): boolean => {
    if (wandered) return true;
    if (held.isConnected && document.activeElement === held) {
      const moved = held.getBoundingClientRect().top - at;
      if (moved) window.scrollBy(0, moved);
    }
    // a refusal may have moved the person to another box of the same form
    const box = document.activeElement;
    const answer = form.isConnected && box instanceof HTMLElement && form.contains(box) ? answerTo(form, before) : undefined;
    if (answer && box instanceof HTMLElement) {
      const under = answer.getBoundingClientRect().bottom + 8 - window.innerHeight;
      const room = box.getBoundingClientRect().top - 8;
      if (under > 0 && room > 0) window.scrollBy(0, Math.min(under, room));
    }
    // from here on the box is held where it is now, so the next redraw does not take that scroll back
    if (held.isConnected) at = held.getBoundingClientRect().top;
    return answer !== undefined && before.get(answer) !== answer.textContent;
  };
  return () => {
    const redrawn = new MutationObserver(() => {
      if (settle()) redrawn.disconnect();
    });
    watching = redrawn;
    redrawn.observe(document.body, { subtree: true, childList: true, characterData: true });
    setTimeout(() => redrawn.disconnect(), REDRAW_MS);
    requestAnimationFrame(() => {
      if (settle()) redrawn.disconnect();
    });
  };
}

/** A press on a form: its place is held and its answer brought into view once `work` is over. */
export async function held(work: () => unknown): Promise<void> {
  const settle = holdPlace();
  try {
    await work();
  } finally {
    settle();
  }
}
