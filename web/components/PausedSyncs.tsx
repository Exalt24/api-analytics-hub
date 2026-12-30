"use client";

import { useEffect, useRef, useState } from "react";
import { announce } from "@/lib/announce";
import { api, errorText, type Connection } from "@/lib/api";
import { focusOn } from "@/lib/focus";

/**
 * The connections the clock has stopped reading, each with why and a way back on. A sync by hand that works lifts the pause too.
 * A viewer key reads the reason and is offered no button.
 */
export function PausedSyncs({ connections, nameOf, mayResume, onResumed }: { connections: readonly Connection[]; nameOf: (c: Connection) => string; mayResume: boolean; onResumed: () => void }) {
  const [resuming, setResuming] = useState("");
  const [refused, setRefused] = useState({ id: "", text: "" });
  // what a resume that worked said. It stays on screen and takes the focus, since the notice with the button is gone by then
  const [done, setDone] = useState("");
  const said = useRef<HTMLParagraphElement>(null);
  useEffect(() => {
    if (done) focusOn(said.current);
  }, [done]);

  async function resume(c: Connection) {
    if (resuming) return;
    setResuming(c.id);
    setRefused({ id: "", text: "" });
    setDone("");
    try {
      await api.resumeSync(c.id);
      const words = `Automatic sync of ${nameOf(c)} is on again.`;
      announce(words);
      setDone(words);
      onResumed();
    } catch (err) {
      setRefused({ id: c.id, text: errorText(err, "Could not reach the server. Check your connection, then try again.") });
    } finally {
      setResuming("");
    }
  }

  const paused = connections
    .filter((c) => c.paused_reason)
    .map((c) => (
      <div className="error" key={c.id}>
        <span>
          Automatic sync of {nameOf(c)} is paused: {c.paused_reason}.
        </span>
        {mayResume ? (
          <button type="button" className="linkish" aria-label={`Resume the sync of ${nameOf(c)}`} aria-disabled={resuming !== "" || undefined} onClick={() => void resume(c)}>
            {resuming === c.id ? "Resuming" : "Resume"}
          </button>
        ) : null}
        {refused.id === c.id ? <span role="alert">{refused.text}</span> : null}
      </div>
    ));
  return (
    <>
      {done ? (
        <p className="ok-note" ref={said} tabIndex={-1}>
          {done}
        </p>
      ) : null}
      {paused}
    </>
  );
}
