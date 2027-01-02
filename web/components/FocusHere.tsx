"use client";

import { useEffect, useRef, type ReactNode } from "react";
import { focusOn } from "@/lib/focus";

/**
 * A sentence that takes the keyboard when it appears as the answer to a load of `place`, or of an address that names none: drawn again by a
 * load of somewhere else it is not that press's answer. `autoFocus` is skipped by the browser when the address names a place on the page.
 */
export function FocusHere({ place, children }: { place: string; children: ReactNode }) {
  const at = useRef<HTMLParagraphElement>(null);
  useEffect(() => {
    if (!window.location.hash || window.location.hash === place) focusOn(at.current, false, true);
  }, [place]);
  return (
    <p ref={at} className="empty" role="status" tabIndex={-1}>
      {children}
    </p>
  );
}
