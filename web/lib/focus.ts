/**
 * The one place the page moves the focus from code.
 *
 * Whatever holds the focus is pressed by the next Enter or Space, and that key is often meant for the page: a double press, or Space to read
 * on. So after an action the focus goes to the words that say what happened, never onto a button: the button beside them is one Tab away. A
 * button given here hands the focus to what it stands in. `harmless` is for a button whose second press loses nothing, said where it is called.
 * `still` leaves the page where it is scrolled.
 *
 * A person who has gone on since their press (by Tab, the pointer or typing) is left where they are: a slow answer would otherwise take the
 * rest of what they type into another box. The answer is still said, by the alert or announcement that carries it. It returns whether it moved.
 */
import { announce } from "./announce";

// COPY-OK: a selector in code, not screen text
const ACTS = 'button, a[href], summary, input[type="button"], input[type="submit"], input[type="reset"]';

/** Set once the person has moved the page themselves since their last press: it is then left where they put it. */
let wandered = false;
/** Set once the person has gone somewhere else since their last press. */
let elsewhere = false;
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
      if (event.key === "Enter" && !on?.matches("textarea")) wandered = elsewhere = false;
      if (event.key === "Tab") elsewhere = true;
      // in a box the other keys move the caret, and on a button Space presses it: neither moves the page
      if (PAGES.has(event.key) || (STEPS.has(event.key) && !on?.matches("input, textarea, select") && !(event.key === " " && on?.matches(ACTS)))) went();
    },
    true,
  );
  // the next press starts afresh; the click that hands a finished file to the browser is the page's own, not a press
  const pressed = (event: Event) => {
    if (!(event.target instanceof HTMLAnchorElement && event.target.download)) wandered = elsewhere = false;
  };
  const gone = () => void (elsewhere = true);
  window.addEventListener("pointerdown", gone, true);
  window.addEventListener("input", gone, true);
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

/**
 * Keeps what was pressed clear of an answer just drawn: out from under one pinned to the foot of the window, and one drawn below the window is
 * brought in, as far as what was pressed stays on it. For a press outside a form, which `holdPlace` does not settle.
 */
export function uncover(answer: Element | null | undefined): void {
  const held = typeof document === "undefined" ? null : document.activeElement;
  if (wandered || !answer || !(held instanceof HTMLElement) || held === document.body || answer.contains(held)) return;
  const at = held.getBoundingClientRect();
  const over = answer.getBoundingClientRect();
  if (at.bottom > over.top && at.top < over.bottom) return void window.scrollBy(0, at.bottom - over.top + 8);
  const under = over.bottom + 8 - window.innerHeight;
  if (under > 0 && answer.parentElement?.contains(held)) window.scrollBy(0, Math.min(under, Math.max(0, at.top - 8)));
}

/** Shut a two press box once it has done its work, leaving a keyboard that was inside it on its name. */
export function shut(box: HTMLDetailsElement): void {
  const inside = box.contains(document.activeElement);
  box.open = false;
  if (inside) focusOn(box.querySelector("summary"));
}

/** For a move the person is asking for with the key they are pressing now (Tab out of a pinned answer): it is made wherever they are. */
export const asked = (): void => void (elsewhere = false);

export function focusOn(target: HTMLElement | null | undefined, harmless = false, still = false): boolean {
  if (!target) return false;
  const on = document.activeElement;
  // what has just been shut or hidden is not somewhere they are
  // COPY-OK: selectors in code, not screen text
  if (elsewhere && on instanceof HTMLElement && on !== target && on.matches(`${ACTS}, input, select, textarea`) && !on.closest("[hidden], details:not([open]) > :not(summary)")) return false;
  const words = harmless || !target.matches(ACTS) ? target : (target.parentElement ?? target);
  // COPY-OK: a selector in code, not screen text
  if (!words.matches(`${ACTS}, input, select, textarea, [tabindex]`)) words.tabIndex = -1;
  words.focus(still || wandered ? { preventScroll: true } : undefined);
  // the first column of a wide table says which row this is: a table left scrolled sideways would cut it off
  const wide = words.matches("tr > :first-child") ? words.closest(".table-wrap") : null;
  if (wide) wide.scrollLeft = 0;
  return true;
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

const OLDER_MS = 30_000;

/** How long after a press's work each redraw is still settled: a slow machine draws what the work brought after the work is over. */
export const REDRAW_MS = 1000;
let watching: MutationObserver | undefined;
const PRESSES = ["pointerdown", "keydown"] as const;

/**
 * Holds the form box that has the focus where it is on the screen, when what arrives above it would push it out of view; brings the answer
 * drawn below the window into view, as far as the box stays on screen; and brings what was pressed out from under an answer pinned to the
 * window. None of it is done once the person has moved the page themselves, and once the answer is being waited on to be drawn, the next
 * press of a key or the pointer ends it: a menu opened then would follow its button off the screen.
 *
 * A dragged scroll bar sends no wheel, touch or key, so it is told by where things are: words arriving above move the box within the page,
 * a scroll moves only the page under the window.
 */
export function holdPlace(): () => void {
  const held = typeof document === "undefined" ? null : document.activeElement;
  const form = held instanceof HTMLElement ? held.closest("form") : null;
  watching?.disconnect();
  if (!(held instanceof HTMLElement) || !form) return () => undefined;
  // where the box is in the window, and where in the page
  let at = held.getBoundingClientRect().top;
  let spot = at + window.scrollY;
  /** How far the page was scrolled when this last left it; unset until it has settled once, as the answer's own focus may scroll before. */
  let left: number | undefined;
  const before = new Map([...document.querySelectorAll(SAID)].map((el) => [el, el.textContent]));
  /** Settles what is drawn now, and says whether the press's answer is part of it. */
  const settle = (): boolean => {
    if (wandered) return true;
    const top = held.isConnected ? held.getBoundingClientRect().top : 0;
    // under a pixel is the rounding of a zoomed screen
    const stayed = held.isConnected && Math.abs(top + window.scrollY - spot) < 1;
    if (left !== undefined && stayed && window.scrollY !== left) return true;
    if (held.isConnected && document.activeElement === held && !stayed) {
      const moved = top - at;
      if (moved) window.scrollBy(0, moved);
    }
    // a refusal may have moved the person to another box of the same form
    const box = document.activeElement;
    const answer = form.isConnected && box instanceof HTMLElement && form.contains(box) ? answerTo(form, before) : undefined;
    if (answer && box instanceof HTMLElement) {
      const over = answer.getBoundingClientRect();
      const here = box.getBoundingClientRect();
      const under = over.bottom + 8 - window.innerHeight;
      const room = here.top - 8;
      if (here.bottom > over.top && here.top < over.bottom) window.scrollBy(0, here.bottom - over.top + 8);
      else if (under > 0 && room > 0) window.scrollBy(0, Math.min(under, room));
    }
    // from here on the box is held where it is now, so the next redraw does not take that scroll back
    if (held.isConnected) {
      at = held.getBoundingClientRect().top;
      spot = at + window.scrollY;
    }
    left = window.scrollY;
    return answer !== undefined && before.get(answer) !== answer.textContent;
  };
  return () => {
    let settled = false;
    const end = () => {
      settled = true;
      redrawn.disconnect();
      // the timer can outlast the page it was set on, which the test runner reports as a fault of whatever ran then
      if (typeof window !== "undefined") for (const press of PRESSES) window.removeEventListener(press, end, true);
    };
    // once the answer is in nothing more is moved, so a later frame does not take back what uncovered the button
    const once = () => {
      if (!settled && settle()) end();
    };
    const redrawn = new MutationObserver(once);
    watching = redrawn;
    redrawn.observe(document.body, { subtree: true, childList: true, characterData: true });
    for (const press of PRESSES) window.addEventListener(press, end, true);
    setTimeout(end, REDRAW_MS);
    requestAnimationFrame(once);
  };
}

/**
 * Holds a focused button where it is on the screen while words are drawn above it. A form's boxes are held by `holdPlace`, and what is inside
 * the pinned answers stays put by itself.
 */
export function keepPlace(): void {
  const held = typeof document === "undefined" ? null : document.activeElement;
  if (!(held instanceof HTMLElement) || held === document.body || held.closest("form, .answers")) return;
  const at = held.getBoundingClientRect().top;
  const pushed = new MutationObserver(() => {
    if (wandered || !held.isConnected || document.activeElement !== held) return;
    const moved = held.getBoundingClientRect().top - at;
    if (moved) window.scrollBy(0, moved);
  });
  pushed.observe(document.body, { subtree: true, childList: true, characterData: true });
  setTimeout(() => pushed.disconnect(), REDRAW_MS);
}

/**
 * A press on "Show older". The button goes when it brings the last entries, and the page would be thrown back to the top of the list: the
 * first of the new ones takes the focus instead. How many arrived is said either way.
 */
export function showOlder(button: HTMLElement, what: string, load: () => unknown): void {
  const region = button.closest("section");
  const list = button.previousElementSibling;
  const had = list?.children.length ?? 0;
  if (region && list) {
    const arrived = new MutationObserver(() => {
      const more = list.children.length - had;
      if (more <= 0) return;
      arrived.disconnect();
      announce(`${more} older ${what} shown.`);
      if (!button.isConnected) focusOn(list.children[had] as HTMLElement);
    });
    arrived.observe(region, { subtree: true, childList: true });
    // a read that fails or brings nothing leaves the button where it was
    setTimeout(() => arrived.disconnect(), OLDER_MS);
  }
  void load();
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
