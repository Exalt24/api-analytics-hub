"use client";

import { focusOn } from "@/lib/focus";

/** The first thing Tab reaches: it moves past the heading, the page links and the key buttons, which every page repeats. */
export function SkipLink() {
  return (
    <a
      className="skip"
      href="#content"
      onClick={(e) => {
        e.preventDefault();
        const main = document.querySelector("main");
        focusOn((main?.querySelector("header")?.nextElementSibling ?? main) as HTMLElement | null);
      }}
    >
      Skip to content
    </a>
  );
}
