"use client";

import { useEffect } from "react";
import { focusOn, showWhole } from "@/lib/focus";

/**
 * Keeps a person on the keyboard where they were.
 *
 * A pressed button often takes itself off the page ("Try again", "Stop", "Remove file", "Show everything"), or a save shuts the box it sits in,
 * and the browser then puts the focus on the body: the next Tab starts again from the top of the page. A control shut inside a closed box hands
 * the focus to the line that opens the box. When the control is gone altogether, the focus is put on what the region the control
 * sat in names with `data-focus-target`, or else on that region's heading. A region is an element marked `data-focus-home`, or a section,
 * or the main element. In a list, where the region has no such line to answer with, the focus stays on the row, or goes to the row that moved into
 * its place, so a long list is not walked again from the top. Code that moves the focus somewhere itself is left alone, because the focus is then
 * not on the body.
 *
 * It is one place rather than one fix for each button, so a button added later is covered too.
 */
const REGION = "[data-focus-home], section, main";

/** The line that opens the outermost closed box a control is shut inside of, if it is shut inside one. */
function openerOf(control: HTMLElement): HTMLElement | null {
  let opener: HTMLElement | null = null;
  for (let box = control.closest("details"); box; box = box.parentElement?.closest("details") ?? null) {
    const line = box.querySelector<HTMLElement>(":scope > summary");
    if (!box.open && line && !line.contains(control)) opener = line;
  }
  return opener;
}

export function FocusKeeper() {
  useEffect(() => {
    let last: HTMLElement | null = null;
    // the regions around the last focused control, nearest first, kept because a removed control no longer knows them
    let regions: HTMLElement[] = [];
    let row: HTMLElement | null = null;
    // whether the control sat in an error box: its Try again belongs to what comes back, not to the page title above it
    let retried = false;
    // whether the control was already inside a closed box when it took the focus: only a box that shuts around it afterwards counts
    let shutThen = false;
    // the rows of the same list, the ones after it first and then the ones before, nearest first
    let beside: HTMLElement[] = [];
    let waiting: ReturnType<typeof setTimeout> | undefined;

    const remember = (event: FocusEvent) => {
      if (!(event.target instanceof HTMLElement)) return;
      last = event.target;
      regions = [];
      for (let el = last.closest<HTMLElement>(REGION); el; el = el.parentElement?.closest<HTMLElement>(REGION) ?? null) regions.push(el);
      retried = last.closest(".error") !== null;
      shutThen = openerOf(last) !== null;
      row = last.closest<HTMLElement>("li, tbody > tr");
      const rows = row?.parentElement ? ([...row.parentElement.children] as HTMLElement[]) : [];
      const at = row ? rows.indexOf(row) : -1;
      beside = [...rows.slice(at + 1), ...rows.slice(0, Math.max(at, 0)).reverse()];
    };

    const lost = (): boolean => {
      if (!last) return false;
      const active = document.activeElement;
      if (active && active !== document.body && active !== last) return false;
      // still on the page, usable and on screen: the person moved away from it themselves
      return !last.isConnected || last.matches(":disabled") || (!shutThen && openerOf(last) !== null);
    };

    const restore = () => {
      if (!lost()) return;
      const opener = !shutThen && last?.isConnected ? openerOf(last) : null;
      if (opener && !opener.closest("[hidden]")) {
        last = null;
        focusOn(opener);
        return;
      }
      const home = regions.find((el) => el.isConnected);
      if (!home) return;
      // a region's own target only: a row's is not the section's, so a removed row does not send the keyboard into another one
      const own = [...home.querySelectorAll<HTMLElement>("[data-focus-target]:not(:disabled)")].find((t) => t.closest(REGION) === home);
      const near = row?.isConnected ? row : beside.find((el) => el.isConnected);
      const kept = near && near !== home && home.contains(near) ? (near.querySelector<HTMLElement>("[data-focus-target]:not(:disabled)") ?? near) : null;
      let target = own ?? kept ?? home.querySelector<HTMLElement>("h1, h2, h3") ?? home;
      if (retried && !own && !kept && home.tagName === "MAIN") {
        // the failure said again, else the first part of what loaded; with neither yet, the next change to the page is waited for
        const back = home.querySelector<HTMLElement>(".error button:not(:disabled)") ?? home.querySelector<HTMLElement>("h2");
        if (!back) return;
        target = back;
      }
      last = null;
      focusOn(target, target.hasAttribute("data-again-safe"));
    };

    // a press of the mouse is left alone: moving the table under it would lose the click
    let pointing = false;
    const point = () => void (pointing = true);
    const key = () => void (pointing = false);
    const reveal = (event: FocusEvent) => {
      const target = event.target;
      if (!pointing && target instanceof Element) requestAnimationFrame(() => showWhole(target));
    };

    const observer = new MutationObserver(() => {
      clearTimeout(waiting);
      // a moment, so that code which moves the focus itself goes first
      waiting = setTimeout(restore, 60);
    });
    observer.observe(document.body, { subtree: true, childList: true, attributes: true, attributeFilter: ["disabled", "open"] });
    document.addEventListener("focusin", remember);
    document.addEventListener("focusin", reveal);
    document.addEventListener("pointerdown", point, true);
    document.addEventListener("keydown", key, true);
    return () => {
      document.removeEventListener("focusin", reveal);
      document.removeEventListener("pointerdown", point, true);
      document.removeEventListener("keydown", key, true);
      observer.disconnect();
      clearTimeout(waiting);
      document.removeEventListener("focusin", remember);
    };
  }, []);
  return null;
}
