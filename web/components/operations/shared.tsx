"use client";

/** What the sections of the Operations page share: reading a list, pressing something that changes it, and saying what happened. */
import { useCallback, useEffect, useRef, useState } from "react";
import { Waiting } from "@/components/Waiting";
import { announce } from "@/lib/announce";
import { errorText, unanswered } from "@/lib/api";

export const UNREACHED = "Could not reach the server. Check your connection, then try again.";

export function useLoaded<T>(read: () => Promise<T>) {
  const [data, setData] = useState(null as T | null);
  const [error, setError] = useState(null as string | null);
  const latest = useRef(0);
  const reader = useRef(read);
  reader.current = read;
  const reload = useCallback(async () => {
    const mine = ++latest.current;
    try {
      const answer = await reader.current();
      if (mine === latest.current) {
        setData(answer);
        setError(null);
      }
    } catch (err) {
      if (mine === latest.current) setError(errorText(err, UNREACHED));
    }
  }, []);
  useEffect(() => {
    void reload();
  }, [reload]);
  return { data, error, reload };
}

export type Change = { doing: string; error: string | null; done: string; run: (what: string, work: () => Promise<string>) => Promise<boolean> };

/** One change at a time. The list is read again after it, and after an answer that never came, since the change may have been made. */
export function useChange(after: () => Promise<unknown>): Change {
  const [doing, setDoing] = useState("");
  const [error, setError] = useState(null as string | null);
  const [done, setDone] = useState("");
  const busy = useRef(false);
  async function run(what: string, work: () => Promise<string>): Promise<boolean> {
    if (busy.current) return false;
    busy.current = true;
    setDoing(what);
    setError(null);
    setDone("");
    try {
      const said = await work();
      setDone(said);
      announce(said);
      await after();
      return true;
    } catch (err) {
      if (unanswered(err)) {
        await after();
        setError("No answer came back, so it may have been done. Look at the list before trying again.");
      } else setError(errorText(err, UNREACHED));
      return false;
    } finally {
      busy.current = false;
      setDoing("");
    }
  }
  return { doing, error, done, run };
}

export function Said({ change, loadError }: { change: Change; loadError?: string | null }) {
  const error = change.error ?? loadError;
  return (
    <>
      {change.doing ? <Waiting what={change.doing} /> : null}
      {error ? (
        <div className="error" role="alert">
          {error}
        </div>
      ) : null}
      {change.done ? <p className="ok-note">{change.done}</p> : null}
    </>
  );
}
