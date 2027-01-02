"use client";

import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { ANNOUNCER_ID, announce } from "@/lib/announce";

/** Where a failure is written on these pages (the same places lib/focus.ts looks for an answer). */
const FAILURES = '.error, [role="alert"], p.bad, span.bad';
const standing = () => new Map([...document.querySelectorAll(FAILURES)].map((node) => [node, node.textContent]));

/**
 * Shown while something takes time. It names the work at once; after two seconds it says it is still working and
 * how long it has been, so a slow answer never looks like a dead button. `onStop` adds a way to give up on it. `quiet` draws the line without
 * saying it, where something else is being said that it must not talk over.
 */
export function Waiting({ what, onStop, quiet = false }: { what: string; onStop?: () => void; quiet?: boolean }) {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const started = Date.now();
    const timer = setInterval(() => setSeconds(Math.floor((Date.now() - started) / 1000)), 500);
    return () => clearInterval(timer);
  }, []);
  // the words change once, after two seconds; the count beside them is for the eye and is not read out every second
  const words = `${what}.${seconds >= 2 ? " Still working" : ""}`;
  // a layout effect, so that the words are taken back in the same step that draws a refusal in their place
  useLayoutEffect(() => (quiet ? undefined : announce(words, true)), [words, quiet]);
  const last = useRef(words);
  useEffect(() => {
    last.current = words;
  }, [words]);
  // once it was said to be still working, its end is said too; a result with words of its own keeps them, and work that ended in a
  // failure now on the page is never called done
  useEffect(() => {
    const before = standing();
    return () => {
      const heard = document.getElementById(ANNOUNCER_ID)?.textContent;
      const failed = [...standing()].some(([node, text]) => text && before.get(node) !== text);
      if (!failed && heard === last.current && last.current.endsWith("Still working")) announce("Done.", true);
    };
  }, []);
  return (
    <p className="waiting">
      <span>
        <span>{words}</span>
        <span aria-hidden="true">{seconds >= 2 ? `, ${seconds} s.` : ""}</span>
      </span>
      {onStop ? (
        <button type="button" className="linkish" onClick={onStop}>
          Stop
        </button>
      ) : null}
    </p>
  );
}
