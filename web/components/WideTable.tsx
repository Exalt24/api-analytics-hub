"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import { padPinned } from "@/lib/pinned";

/** A table that may be wider than its box. It says so whenever it is, on any screen. */
export function WideTable({ label, children, cue = "muted small wide-cue", wrap = "table-wrap", hidden = false }: { label: string; children: ReactNode; cue?: string; wrap?: string; hidden?: boolean }) {
  const box = useRef<HTMLDivElement>(null);
  const [over, setOver] = useState(false);
  useEffect(() => {
    const element = box.current;
    if (!element) return;
    const look = () => {
      setOver(element.scrollWidth > element.clientWidth + 1);
      padPinned(element);
    };
    look();
    if (typeof ResizeObserver === "undefined") return;
    const watch = new ResizeObserver(look);
    watch.observe(element);
    if (element.firstElementChild) watch.observe(element.firstElementChild);
    return () => watch.disconnect();
  }, []);
  return (
    <>
      <p className={over && !hidden ? `${cue} on` : cue}>Scroll the table sideways for more columns.</p>
      <div ref={box} className={wrap} tabIndex={0} role="region" aria-label={label} hidden={hidden}>
        {children}
      </div>
    </>
  );
}
