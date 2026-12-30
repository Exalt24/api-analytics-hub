"use client";

import { useEffect, useState } from "react";
import { announce } from "@/lib/announce";

/**
 * Shown while something takes time. It names the work at once; after two seconds it says it is still working and
 * how long it has been, so a slow answer never looks like a dead button. `onStop` adds a way to give up on it.
 */
export function Waiting({ what, onStop }: { what: string; onStop?: () => void }) {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const started = Date.now();
    const timer = setInterval(() => setSeconds(Math.floor((Date.now() - started) / 1000)), 500);
    return () => clearInterval(timer);
  }, []);
  // the words change once, after two seconds; the count beside them is for the eye and is not read out every second
  const words = `${what}.${seconds >= 2 ? " Still working" : ""}`;
  useEffect(() => announce(words), [words]);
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
