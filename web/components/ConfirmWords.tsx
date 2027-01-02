"use client";

import { useEffect } from "react";

/**
 * Ties what a confirm block says is lost to the buttons that do the deed, so a person who only tabs hears it with the button.
 *
 * Every paragraph of a `details.ask` that comes before a button of the same block describes that button; one that comes after it belongs to the next
 * one. A block inside another keeps its words to its own buttons, and a hint under a box is that box's and no warning. It is
 * done when the block is opened and again when a button takes the focus, since what a warning counts can change while it is open. It is one
 * place rather than one id for each block, so a block added later is covered too. A button that already names its description is left alone.
 */
const OURS = "data-warned";
let made = 0;

function describe(block: Element) {
  const own = (element: Element) => element.closest("details.ask") === block;
  const hints = new Set([...block.querySelectorAll("input, select, textarea")].flatMap((box) => box.getAttribute("aria-describedby")?.split(" ") ?? []));
  const words = [...block.querySelectorAll("p")].filter(
    (p) => own(p) && !p.querySelector("button, input, select, textarea") && !p.closest("label, .field-box") && !(p.id && hints.has(p.id)),
  );
  for (const button of [...block.querySelectorAll("button")].filter(own)) {
    if (button.hasAttribute("aria-describedby") && !button.hasAttribute(OURS)) continue;
    const ids = words
      .filter((p) => p.compareDocumentPosition(button) & Node.DOCUMENT_POSITION_FOLLOWING)
      .map((p) => (p.id ||= `warning-${++made}`));
    if (ids.length === 0) continue;
    button.setAttribute("aria-describedby", ids.join(" "));
    button.setAttribute(OURS, "");
  }
}

export function ConfirmWords() {
  useEffect(() => {
    const onEvent = (event: Event) => {
      const block = (event.target as Element | null)?.closest?.("details.ask");
      if (block) describe(block);
    };
    // `toggle` does not bubble, so it is caught on the way down
    document.addEventListener("toggle", onEvent, true);
    document.addEventListener("focusin", onEvent);
    return () => {
      document.removeEventListener("toggle", onEvent, true);
      document.removeEventListener("focusin", onEvent);
    };
  }, []);
  return null;
}
