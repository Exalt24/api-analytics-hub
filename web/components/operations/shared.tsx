"use client";

/** What the sections of the Operations page share: reading a list, pressing something that changes it, and saying what happened. */
import { createContext, useCallback, useContext, useEffect, useId, useRef, useState, type ReactNode } from "react";
import { MISSED } from "@/components/Answer";
import { TryAgain } from "@/components/TryAgain";
import { Waiting } from "@/components/Waiting";
import { announce } from "@/lib/announce";
import { useLateWrites } from "@/lib/late";
import { ApiError, errorText, unanswered } from "@/lib/api";
import { clearMarks, markBox } from "@/lib/boxes";
import { useFailure } from "@/lib/failure";
import { focusOn, holdPlace, moved, uncover } from "@/lib/focus";
import { dropDraft, redraft, settle as settleDraft } from "@/lib/drafts";

export const UNREACHED = "Could not reach the server. Check your connection, then try again.";

type FirstRead = { failed: string | null; retry: () => Promise<unknown> };
const Board = createContext(null as null | ((id: string, read: FirstRead | null) => void));

/** One line while the sections are first read, and one failure with a way to try again, however many of them it stopped. */
export function FirstReads({ arrived: given, children }: { arrived?: { current: boolean }; children: ReactNode }) {
  // held by the page where it lives longer than one reading of it
  const own = useRef(false);
  const arrived = given ?? own;
  const [reads, setReads] = useState({} as Record<string, FirstRead>);
  const report = useCallback((id: string, read: FirstRead | null) => {
    setReads((all) => {
      const next = { ...all };
      delete next[id];
      return read ? { ...next, [id]: read } : next;
    });
  }, []);
  const waiting = Object.values(reads);
  // once everything has been read, a section that mounts again (a tool was connected) is not announced: the answer about the tool is being said
  const began = useRef(false);
  const done = useRef(false);
  if (waiting.length > 0) began.current = true;
  else if (began.current) done.current = true;
  useEffect(() => {
    // a link to one section of the page is gone to once what stands above it has been read and has stopped growing. Once: a change of key reads
    // everything again with the same address, and must leave the person at the list they chose it from. A failed read keeps them by its sentence.
    if (arrived.current || !began.current || waiting.length > 0) return;
    arrived.current = true;
    const target = document.getElementById(window.location.hash.slice(1));
    if (!target || moved()) return;
    // someone who has gone on to a box or another control while the lists were read is left there
    const at = document.activeElement;
    if (at?.matches("input, select, textarea, button, a[href], summary") && !at.closest("nav.jumps")) return;
    target.scrollIntoView?.();
    focusOn(target, false, true);
  });
  const failures = [...new Set(waiting.flatMap((r) => (r.failed ? [r.failed] : [])))];
  return (
    <Board.Provider value={report}>
      {failures.length > 0 ? (
        <div className="error">
          <span role="alert">{failures.join(" ")}</span>
          <TryAgain press={() => Promise.all(waiting.map((r) => (r.failed ? r.retry() : undefined)))} />
        </div>
      ) : waiting.length > 0 ? (
        <Waiting what="Loading" quiet={done.current} />
      ) : null}
      {children}
    </Board.Provider>
  );
}

/** `error` is a failure to read again what is already on screen; a failure to read it at all is said once, by FirstReads. */
export function useLoaded<T>(read: () => Promise<T>) {
  const [data, setData] = useState(null as T | null);
  const [error, setError] = useFailure();
  const latest = useRef(0);
  const reader = useRef(read);
  reader.current = read;
  /** `again` is a press (Try again, Find): a failure that reads as the one on screen is then said. */
  const reload = useCallback(async (again?: boolean) => {
    const mine = ++latest.current;
    try {
      const answer = await reader.current();
      if (mine === latest.current) {
        setData(answer);
        setError(null);
      }
    } catch (err) {
      if (mine === latest.current) setError(errorText(err, UNREACHED), again);
    }
  }, [setError]);
  useEffect(() => {
    void reload();
  }, [reload]);
  useLateWrites(reload);
  const report = useContext(Board);
  const id = useId();
  const unread = data === null;
  useEffect(() => {
    // the failure and its button stay until the answer, so the keyboard is not thrown to the top
    const retry = () => reload(true);
    report?.(id, unread ? { failed: error, retry } : null);
    return () => report?.(id, null);
  }, [report, id, unread, error, reload]);
  return { data, error: unread && report ? null : error, reload };
}

/** A list that shows only its newest entries takes what is looked for from here; `read` is its call, with or without it. */
export function useFound<T>(read: (find?: string) => Promise<T>, found?: (answer: T, asked: string) => string) {
  const find = useRef("");
  // set by a press of Find, so that what it found is said once and a later reading of the list says nothing
  const tell = useRef(false);
  const [sought, setSought] = useState("");
  const list = useLoaded(async () => {
    const asked = find.current;
    const answer = await (asked ? read(asked) : read());
    setSought(asked);
    if (tell.current && found) {
      tell.current = false;
      announce(found(answer, asked));
    }
    return answer;
  });
  const look = useCallback(
    (words: string) => {
      find.current = words;
      tell.current = true;
      void list.reload(true);
    },
    [list.reload],
  );
  return { ...list, sought, look };
}

/** The word that there are more than are listed, and the way to any of them. */
export function Finder({ label, older, sought, note, look }: { label: string; older?: boolean; sought: string; note: string; look: (words: string) => void }) {
  if (!older && !sought) return null;
  return (
    <>
      {sought ? null : <p className="muted small">{note}</p>}
      <form
        data-forgets="a search"
        className="signing-form"
        aria-label={label}
        onSubmit={(e) => {
          e.preventDefault();
          look(String(new FormData(e.currentTarget).get("find") ?? "").trim());
        }}
        noValidate
      >
        <label className="field">
          {label}
          <input type="search" name="find" autoComplete="off" />
        </label>
        <button type="submit" className="primary">
          Find
        </button>
      </form>
    </>
  );
}

export type Change = { doing: string; error: string | null; done: string; missed?: boolean; errorId?: string; run: (what: string, work: () => Promise<string>, reads?: boolean) => Promise<boolean>; quiet: () => void };

/** One change at a time. The list is read again after it, and after an answer that never came, since the change may have been made. */
export function useChange(after: () => Promise<unknown>): Change {
  const [doing, setDoing] = useState("");
  const [error, setError] = useState(null as string | null);
  const [done, setDone] = useState("");
  const [missed, setMissed] = useState(false);
  // the press on its way, told apart from another by its words, its button and what its form held
  const running = useRef(null as string | null);
  const errorId = useId();
  async function run(what: string, work: () => Promise<string>, reads?: boolean): Promise<boolean> {
    // the form this was pressed in, if it was a form, so that a refusal can mark its box
    const form = document.activeElement?.closest("form") ?? null;
    const press = JSON.stringify([what, document.activeElement?.getAttribute("aria-label"), form ? [...new FormData(form)].map(([k, v]) => (typeof v === "string" ? [k, v] : [k, v.name, v.size, v.lastModified])) : null]);
    if (running.current !== null) {
      // the same press twice is one press; anything else is answered, so that nobody takes it for done
      if (press !== running.current) {
        setMissed(true);
        announce(MISSED);
      }
      return false;
    }
    running.current = press;
    setMissed(false);
    const settle = holdPlace();
    if (form) clearMarks(form);
    dropDraft(form);
    clearMarks(document.body, errorId);
    setDoing(what);
    setError(null);
    setDone("");
    try {
      const said = await work();
      // an empty answer is a refusal the section has already spoken: nothing was taken, so what was typed is kept, and the list is not read
      // again, which could redraw the form over it (a section that changed something part way reads its list itself)
      if (!said) {
        redraft(form);
        return false;
      }
      // emptied by now where it went; a page moved on from keeps nothing
      if (form?.isConnected) settleDraft(form);
      setDone(said);
      announce(said);
      await after();
      return true;
    } catch (err) {
      redraft(form);
      // read before the list is read again, which can take the row and its boxes away
      const typed = wordsTyped(form, err);
      // a download changes nothing and the list cannot show whether a file arrived: it is only said that none did
      if (unanswered(err) && !reads) {
        await after();
        setError("No answer came back, so it may have been done. Look at the list before trying again.");
      } else {
        // 424: a vendor failed part way, and part of the change may stand, so the list is read again
        // 409: someone changed it on another screen, so the list is read again before the next press. 404: it is gone, and so should its row be
        if (err instanceof ApiError && (err.status === 424 || err.status === 409 || err.status === 404)) await after();
        setError(errorText(err, UNREACHED) + typed);
        if (form && err instanceof ApiError) markRefused(form, err, errorId);
      }
      return false;
    } finally {
      settle();
      running.current = null;
      setDoing("");
    }
  }
  /** Takes away what was said about the last press, when what it was said about has been replaced. */
  const quiet = () => {
    clearMarks(document.body, errorId);
    setError(null);
    setDone("");
    setMissed(false);
  };
  return { doing, error, done, missed, errorId, run, quiet };
}

/** What was typed into a row's boxes, when the refusal is that the row is gone or is no longer what was shown. Never a password. */
function wordsTyped(form: HTMLFormElement | null | undefined, err: unknown): string {
  if (!(err instanceof ApiError && (err.status === 404 || err.status === 409)) || !form?.closest("li, tbody > tr")) return "";
  const words = [...form.querySelectorAll<HTMLInputElement | HTMLTextAreaElement>('textarea, input:not([type]), input[type="text"], input[type="email"], input[type="number"], input[type="date"], input[type="search"]')]
    .filter((box) => box.value !== box.defaultValue && box.value.trim())
    .map((box) => box.value.trim());
  return words.length ? ` You had typed: ${words.join(", ")}.` : "";
}

/** The first of the named fields this form has. A section that asks for something itself names none: the box that lacks it is found here. */
function markRefused(form: HTMLFormElement, err: ApiError, errorId: string) {
  for (const name of err.fields) if (markBox(form, name, errorId)) return;
  if (err.status !== 422) return;
  // a sentence that starts with a box's own label ("Date: ...") is about that box
  const head = /^([A-Z][A-Za-z ]*): /.exec(err.message)?.[1];
  const headed = head ? [...form.querySelectorAll<HTMLInputElement>("input, textarea, select")].find((one) => one.closest("label")?.textContent?.trim().startsWith(head)) : undefined;
  if (headed && markBox(form, headed.name, errorId)) return;
  if (!/^(Give|Write|Each) /.test(err.message)) return;
  const boxes = [...form.querySelectorAll<HTMLInputElement | HTMLTextAreaElement>("input, textarea")].filter((box) => box.type !== "checkbox" && box.type !== "radio");
  const lacking = (box: HTMLInputElement | HTMLTextAreaElement) =>
    (!box.value.trim() && !box.closest("label")?.textContent?.includes("(optional)")) ||
    (box.getAttribute("inputmode") === "numeric" && !(/^\s*\d+\s*$/.test(box.value) && Number(box.value) > 0));
  const box = boxes.find(lacking) ?? boxes.find((one) => one.tagName === "TEXTAREA");
  if (box) markBox(form, box.name, errorId);
}

/** It stays on screen while its section is (`.said` in globals.css), so that the answer is seen wherever in a long list the button was. */
export function Said({ change, loadError }: { change: Change; loadError?: string | null }) {
  // a read that failed earlier is not said again while a press is under way: the press reads the list again, and says so if that fails too
  const error = change.error ?? (change.doing ? null : loadError);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => uncover(box.current), [change.doing, change.done, error, change.missed]);
  if (!change.doing && !error && !change.done && !change.missed) return null;
  return (
    <div className="said" ref={box}>
      {change.doing ? <Waiting what={change.doing} /> : null}
      {error ? (
        <div className="error" role="alert" id={change.errorId} data-focus-target>
          {error}
        </div>
      ) : null}
      {change.done ? <p className="ok-note">{change.done}</p> : null}
      {change.missed ? <p className="bad small">{MISSED}</p> : null}
    </div>
  );
}
