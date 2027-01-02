"use client";

/** For a part of a page that does one thing at a time: a press made while another is on its way is answered, never dropped without a word. */
import { useEffect, useRef, useState } from "react";
import { MISSED } from "@/components/Answer";
import { announce } from "@/lib/announce";

/**
 * `turnedAway(press)` is asked first by every press: true means one is on its way and this one must not go on. `press` is what it would do, with what
 * it holds: the same press twice is one press and is let pass in silence, any other is said, and `note` is the line to show for it.
 */
export function useOnePress(busy: boolean) {
  const running = useRef<string | null>(null);
  const [missed, setMissed] = useState(false);
  useEffect(() => {
    if (!busy) running.current = null;
  }, [busy]);
  function turnedAway(press: string): boolean {
    if (!busy) {
      running.current = press;
      setMissed(false);
      return false;
    }
    if (running.current !== press) {
      setMissed(true);
      announce(MISSED);
    }
    return true;
  }
  return { turnedAway, note: missed ? <p className="bad small">{MISSED}</p> : null };
}
