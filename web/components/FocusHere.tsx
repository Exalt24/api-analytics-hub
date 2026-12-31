"use client";

import { useEffect, useRef, type ReactNode } from "react";
import { focusOn } from "@/lib/focus";

/** A sentence that takes the keyboard when it appears. `autoFocus` is skipped by the browser when the address names a place on the page. */
export function FocusHere({ children }: { children: ReactNode }) {
  const at = useRef<HTMLParagraphElement>(null);
  useEffect(() => focusOn(at.current, false, true), []);
  return (
    <p ref={at} className="empty" role="status" tabIndex={-1}>
      {children}
    </p>
  );
}
