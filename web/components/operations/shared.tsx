"use client";

/** What the sections of the Operations page share: reading a list, pressing something that changes it, and saying what happened. */
import { useCallback, useEffect, useId, useRef, useState } from "react";
import { Waiting } from "@/components/Waiting";
import { announce } from "@/lib/announce";
import { ApiError, errorText, unanswered } from "@/lib/api";
import { clearMarks, markBox } from "@/lib/boxes";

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

export type Change = { doing: string; error: string | null; done: string; errorId?: string; run: (what: string, work: () => Promise<string>) => Promise<boolean> };

/** One change at a time. The list is read again after it, and after an answer that never came, since the change may have been made. */
export function useChange(after: () => Promise<unknown>): Change {
  const [doing, setDoing] = useState("");
  const [error, setError] = useState(null as string | null);
  const [done, setDone] = useState("");
  const busy = useRef(false);
  const errorId = useId();
  async function run(what: string, work: () => Promise<string>): Promise<boolean> {
    if (busy.current) return false;
    busy.current = true;
    // the form this was pressed in, if it was a form, so that a refusal can mark its box
    const form = document.activeElement?.closest("form") ?? null;
    if (form) clearMarks(form);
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
      } else {
        setError(errorText(err, UNREACHED));
        if (form && err instanceof ApiError) markRefused(form, err, errorId);
      }
      return false;
    } finally {
      busy.current = false;
      setDoing("");
    }
  }
  return { doing, error, done, errorId, run };
}

/** The first of the named fields this form has. A section that asks for something itself names none: the box that lacks it is found here. */
function markRefused(form: HTMLFormElement, err: ApiError, errorId: string) {
  for (const name of err.fields) if (markBox(form, name, errorId)) return;
  if (err.status !== 422 || !/^(Give|Write|Each) /.test(err.message)) return;
  const boxes = [...form.querySelectorAll<HTMLInputElement | HTMLTextAreaElement>("input, textarea")].filter((box) => box.type !== "checkbox" && box.type !== "radio");
  const lacking = (box: HTMLInputElement | HTMLTextAreaElement) =>
    (!box.value.trim() && !box.closest("label")?.textContent?.includes("(optional)")) ||
    (box.getAttribute("inputmode") === "numeric" && !(/^\s*\d+\s*$/.test(box.value) && Number(box.value) > 0));
  const box = boxes.find(lacking) ?? boxes.find((one) => one.tagName === "TEXTAREA");
  if (box) markBox(form, box.name, errorId);
}

/** It stays on screen while its section is (`.said` in globals.css), so that the answer is seen wherever in a long list the button was. */
export function Said({ change, loadError }: { change: Change; loadError?: string | null }) {
  const error = change.error ?? loadError;
  if (!change.doing && !error && !change.done) return null;
  return (
    <div className="said">
      {change.doing ? <Waiting what={change.doing} /> : null}
      {error ? (
        <div className="error" role="alert" id={change.errorId}>
          {error}
        </div>
      ) : null}
      {change.done ? <p className="ok-note">{change.done}</p> : null}
    </div>
  );
}
