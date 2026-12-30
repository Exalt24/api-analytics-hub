/**
 * A table wider than its box keeps its first column in view. A control reached by the keyboard must then stop clear of that column, not under it,
 * so the box is told to scroll that far short: `scroll-padding-left` of the column's own width, which changes with the screen and the words in it.
 */
import { useCallback, useRef } from "react";

export function padPinned(box: HTMLElement): void {
  const first = box.querySelector<HTMLElement>("th:first-child");
  const pinned = first !== null && getComputedStyle(first).position === "sticky";
  box.style.scrollPaddingLeft = pinned ? `${first.offsetWidth + 4}px` : "";
}

/** A ref for the box of such a table. */
export function usePinned(): (box: HTMLElement | null) => void {
  const watch = useRef<ResizeObserver | null>(null);
  return useCallback((box: HTMLElement | null) => {
    watch.current?.disconnect();
    watch.current = null;
    if (!box) return;
    padPinned(box);
    if (typeof ResizeObserver === "undefined") return;
    watch.current = new ResizeObserver(() => padPinned(box));
    watch.current.observe(box);
    if (box.firstElementChild) watch.current.observe(box.firstElementChild);
  }, []);
}
