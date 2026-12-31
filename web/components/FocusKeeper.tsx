"use client";

import { useEffect } from "react";
import { focusOn } from "@/lib/focus";

/**
 * Keeps a person on the keyboard where they were.
 *
 * A pressed button often takes itself off the page ("Try again", "Stop", "Remove file", "Show everything"), and the browser then puts the
 * focus on the body: the next Tab starts again from the top of the page. When that happens, the focus is put on what the region the control
 * sat in names with `data-focus-target`, or else on that region's heading. A region is an element marked `data-focus-home`, or a section,
 * or the main element. Code that moves the focus somewhere itself is left alone, because the focus is then not on the body.
 *
 * It is one place rather than one fix for each button, so a button added later is covered too.
 */
const REGION = "[data-focus-home], section, main";

export function FocusKeeper() {
  useEffect(() => {
    let last: HTMLElement | null = null;
    // the regions around the last focused control, nearest first, kept because a removed control no longer knows them
    let regions: HTMLElement[] = [];
    let waiting: ReturnType<typeof setTimeout> | undefined;

    const remember = (event: FocusEvent) => {
      if (!(event.target instanceof HTMLElement)) return;
      last = event.target;
      regions = [];
      for (let el = last.closest<HTMLElement>(REGION); el; el = el.parentElement?.closest<HTMLElement>(REGION) ?? null) regions.push(el);
    };

    const lost = (): boolean => {
      if (!last) return false;
      const active = document.activeElement;
      if (active && active !== document.body && active !== last) return false;
      // still on the page and usable: the person moved away from it themselves
      return !last.isConnected || last.matches(":disabled");
    };

    const restore = () => {
      if (!lost()) return;
      const home = regions.find((el) => el.isConnected);
      if (!home) return;
      // a region's own target only: a row's is not the section's, so a removed row does not send the keyboard into another one
      const own = [...home.querySelectorAll<HTMLElement>("[data-focus-target]:not(:disabled)")].find((t) => t.closest(REGION) === home);
      const target = own ?? home.querySelector<HTMLElement>("h1, h2, h3") ?? home;
      last = null;
      focusOn(target, target.hasAttribute("data-again-safe"));
    };

    const observer = new MutationObserver(() => {
      clearTimeout(waiting);
      // a moment, so that code which moves the focus itself goes first
      waiting = setTimeout(restore, 60);
    });
    observer.observe(document.body, { subtree: true, childList: true, attributes: true, attributeFilter: ["disabled"] });
    document.addEventListener("focusin", remember);
    return () => {
      observer.disconnect();
      clearTimeout(waiting);
      document.removeEventListener("focusin", remember);
    };
  }, []);
  return null;
}
