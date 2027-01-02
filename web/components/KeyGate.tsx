"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { isViewer, type Account } from "@/lib/account";
import { announce } from "@/lib/announce";
import { cleanKey } from "@/lib/clean-key";
import { api, ApiError, typable } from "@/lib/api";
import { forgetClients, keptClients, rememberClient, type KeptClient } from "@/lib/clients";
import { focusOn } from "@/lib/focus";
import { stopAfter } from "@/lib/messages";
import { Waiting } from "@/components/Waiting";
import { forgetDrafts } from "@/lib/drafts";

/**
 * Lets a visitor supply an API key, with the read-only demo key one click away.
 *
 * WHY THIS EXISTS. Without it the deployed dashboard greets a stranger with
 * "401: missing bearer token", which is technically correct and completely
 * useless: a demo link that shows nothing is worse than no link. The visitor has
 * no way to know a key is even the missing piece.
 *
 * WHY THE DEMO KEY IS SAFE TO PUT IN THE PAGE. It is a VIEWER key on a demo
 * tenant whose only data is fake orders on a Shopify development store. Viewer
 * cannot trigger a sync, cannot write, and cannot read another tenant, and that
 * last part is enforced by row level security rather than by this component. The
 * key is also revocable in one UPDATE, since revocation is a timestamp on the
 * row rather than a deletion.
 *
 * Signing in with the viewer key shows the role split: the page names the role and
 * offers no button the server would refuse.
 */

// A deployment that wants a one-click viewer sign-in sets NEXT_PUBLIC_DEMO_VIEWER_KEY to a viewer key of its own; with it unset (the default) the button is not shown.
// The hosted demo this repo once shipped a key for is offline, so no key is committed any more.
const DEMO_VIEWER_KEY = process.env.NEXT_PUBLIC_DEMO_VIEWER_KEY ?? "";

/** The bounds lib/report/input.ts and lib/inventory/input.ts hold a key to, stated here so they are met before the server refuses. */
const KEY_MIN = 8;
const KEY_MAX = 200;

// COPY-OK: a type in code, not screen text
type Stored = boolean | null;

/** What the key bar says of a saved key. It claims "signed in" only for a key the server accepted. */
const KEY_LINE: Record<Account["state"], string> = {
  none: "Checking your key.",
  checking: "Checking your key.",
  // COPY-OK: the dashboard already calls it an API key
  ok: "Signed in with an API key.",
  // COPY-OK: the dashboard already calls it an API key
  refused: "The saved API key was not accepted.",
  unchecked: "A key is saved. It could not be checked yet.",
};

type Props = {
  /** Gets the key that is now stored, or null after a sign out. */
  onSet: (key: string | null) => void;
  /** The third step: what to do on this page once signed in. */
  next: string;
  /** What the server said of the key. */
  account: Account;
  /** The one line a viewer reads: what this page does not offer them, and which key would. */
  readOnly?: string;
};

export function KeyGate({ onSet, next, account, readOnly }: Props) {
  const [value, setValue] = useState("");
  // COPY-OK: a type argument in code, not screen text
  const [hasKey, setHasKey] = useState<Stored>(null);
  const [problem, setProblem] = useState("");
  // A press here removes the control that was pressed, so focus is put on what took its place. Never on a page load.
  const pressed = useRef(false);
  // never "Sign out": the next Space or Enter, meant for the page, would forget the key
  const signedInLine = useRef<HTMLSpanElement>(null);
  const input = useRef<HTMLInputElement>(null);
  // the other accounts this browser has signed in to, and whether the box for one more is open
  const [clients, setClients] = useState<KeptClient[]>([]);
  const [adding, setAdding] = useState(false);
  const addAnother = useRef<HTMLButtonElement>(null);
  // the key that was working when another was typed: it comes back if the server refuses the new one
  const working = useRef<{ key: string; name?: string } | null>(null);
  // the second key the server is being asked about, and the number of the newest asking: an answer to an older one is dropped
  const [trying, setTrying] = useState<string | null>(null);
  const asking = useRef(0);
  const drop = () => {
    asking.current += 1;
    setTrying(null);
  };
  useEffect(() => () => void (asking.current += 1), []);

  useEffect(() => {
    if (!pressed.current) return;
    pressed.current = false;
    focusOn((adding || !hasKey ? input : signedInLine).current);
  }, [hasKey, adding]);

  // a key the server accepted is kept under its account's name, so that moving between clients takes one choice and no pasting
  const name = account.state === "ok" ? account.name : undefined;
  const slug = account.state === "ok" ? account.slug : undefined;
  const role = account.state === "ok" ? account.role : undefined;
  useEffect(() => {
    const key = window.localStorage.getItem("apiKey");
    setClients(key && name && role ? rememberClient({ key, name, slug: slug ?? name, role }) : keptClients());
  }, [name, slug, role]);

  // what the server said of a key it did not take is read out: the line it is written in was made with its words already in it
  const state = hasKey ? account.state : "none";
  const restore = useRef(onSet);
  restore.current = onSet;
  useEffect(() => {
    const before = working.current;
    if (state === "ok") working.current = null;
    if (state === "refused" && before) {
      working.current = null;
      window.localStorage.setItem("apiKey", before.key);
      setProblem(`That key was not accepted, so you are still signed in to ${before.name ?? "the account you had"}.`);
      restore.current(before.key);
      return;
    }
    if (state === "refused" || state === "unchecked") announce(KEY_LINE[state]);
  }, [state]);

  // Signed out, or in as another account, in another tab: this one follows, so nothing here goes on using the old key.
  const followed = useRef(onSet);
  followed.current = onSet;
  useEffect(() => {
    const follow = (event: StorageEvent) => {
      if (event.key !== null && event.key !== "apiKey") return;
      const now = window.localStorage.getItem("apiKey");
      setHasKey(Boolean(now));
      setProblem("");
      asking.current += 1;
      setTrying(null);
      followed.current(now);
    };
    window.addEventListener("storage", follow);
    return () => window.removeEventListener("storage", follow);
  }, []);

  useEffect(() => {
    // Read in an effect, never during render: localStorage does not exist on the
    // server and touching it in the render path is a hydration mismatch.
    setHasKey(Boolean(window.localStorage.getItem("apiKey")));
  }, []);

  function refuse(words: string) {
    // the same words as are already shown change nothing on the page, and so would not be heard again
    if (words === problem) announce(words);
    setProblem(words);
    focusOn(input.current);
  }

  function save(key: string) {
    // chat and email leave characters behind that cannot be seen
    const trimmed = cleanKey(key);
    if (trimmed.length < KEY_MIN) return refuse(`That key is too short. Paste all of it, at least ${KEY_MIN} characters.`);
    if (!typable(trimmed)) return refuse("That key was not accepted. Paste the whole key again.");
    setProblem("");
    drop();
    const current = window.localStorage.getItem("apiKey");
    if (!current || current === trimmed || account.state !== "ok") return use(trimmed);
    // Over a key that works, the new one is tried before the page is given it: the page would read with it, fail, and say to sign out.
    const before = { key: current, name: account.name };
    const mine = asking.current;
    setTrying(trimmed);
    void api
      .me(trimmed)
      .then(
        () => true,
        // a server that cannot be asked refuses nothing: the key is taken, and put back if it is refused later
        (err: unknown) => !(err instanceof ApiError && (err.status === 401 || err.status === 403)),
      )
      .then((taken) => {
        if (mine !== asking.current) return;
        setTrying(null);
        if (taken) return use(trimmed, before);
        pressed.current = adding;
        setAdding(false);
        setValue("");
        setProblem(`That key was not accepted, so you are still signed in to ${before.name ?? "the account you had"}.`);
      });
  }

  function use(key: string, before?: { key: string; name?: string }) {
    if (before) working.current = before;
    pressed.current = true;
    window.localStorage.setItem("apiKey", key);
    setAdding(false);
    setValue("");
    setHasKey(true);
    onSet(key);
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    if (value.trim()) save(value);
  }

  function clear() {
    pressed.current = true;
    drop();
    working.current = null;
    setProblem("");
    window.localStorage.removeItem("apiKey");
    // signing out leaves no key behind, the kept ones included
    forgetClients();
    forgetDrafts();
    setClients([]);
    setAdding(false);
    setHasKey(false);
    onSet(null);
  }

  if (hasKey === null) return null;

  const current = hasKey ? window.localStorage.getItem("apiKey") : null;

  if (hasKey && !adding) {
    return (
      <>
        <div className="keybar">
          <span ref={signedInLine} tabIndex={-1} className={account.state === "refused" ? "bad" : "muted"}>
            {KEY_LINE[account.state]}
          </span>
          {account.state === "ok" && account.name ? <span className="muted">Account: {account.name}{stopAfter(account.name)}</span> : null}
          {account.state === "ok" ? <span className="muted">Your role: {account.role}.</span> : null}
          {clients.length > 1 || (clients.length === 1 && clients[0].key !== current && (account.state === "refused" || account.state === "unchecked")) ? (
            <label className="keybar-client">
              Client
              <select value={trying ?? (clients.some((c) => c.key === current) ? (current ?? "") : "")} onChange={(e) => save(e.target.value)}>
                {clients.some((c) => c.key === current) ? null : (
                  <option value="" disabled>
                    Choose a client
                  </option>
                )}
                {clients.map((c) => (
                  <option key={c.key} value={c.key}>
                    {c.name} ({c.role})
                  </option>
                ))}
              </select>
            </label>
          ) : null}
          <button
            ref={addAnother}
            type="button"
            className="linkish"
            onClick={() => {
              pressed.current = true;
              // the empty box that opens carries nothing of the last key that was refused
              setProblem("");
              setAdding(true);
            }}
          >
            Add another key
          </button>
          <button type="button" className="linkish" onClick={clear}>
            Sign out
          </button>
        </div>
        {trying ? <Waiting what="Checking the key" /> : null}
        {problem ? (
          <p className="bad small" role="alert">
            {problem}
          </p>
        ) : null}
        {readOnly && isViewer(account) ? <p className="muted small">{readOnly}</p> : null}
      </>
    );
  }

  return (
    <div className="keygate">
      {/* COPY-OK: the dashboard already calls it an API key */}
      <p>{adding ? "Paste the key of another account. You can then switch between them." : "This page needs your API key. It decides which account you see."}</p>
      <ol className="steps">
        {/* COPY-OK: the dashboard already calls it an API key */}
        <li>Paste your API key. Your account admin has it.</li>
        <li>Press Use key.</li>
        <li>{next}</li>
      </ol>
      <form data-forgets="a key is never written down" className="keygate-row" onSubmit={submit} noValidate>
        <input
          ref={input}
          type="password"
          placeholder="aah_..."
          value={value}
          maxLength={KEY_MAX}
          onChange={(e) => setValue(e.target.value)}
          aria-label="API key"
          {...(problem ? { "aria-invalid": true, "aria-describedby": "key-problem" } : {})}
        />
        <button type="submit" className="primary" disabled={!value.trim()}>
          Use key
        </button>
        {adding ? (
          <button
            type="button"
            className="linkish"
            onClick={() => {
              pressed.current = true;
              drop();
              setValue("");
              setProblem("");
              setAdding(false);
            }}
          >
            Keep the current key
          </button>
        ) : null}
        {DEMO_VIEWER_KEY && (
          <button type="button" className="linkish" onClick={() => save(DEMO_VIEWER_KEY)}>
            use the read-only demo key
          </button>
        )}
      </form>
      {trying ? <Waiting what="Checking the key" /> : null}
      {problem ? (
        <p className="bad small" role="alert" id="key-problem">
          {problem}
        </p>
      ) : null}
      {DEMO_VIEWER_KEY && (
        <p className="muted small">The demo key reads sample test orders. It cannot start a sync.</p>
      )}
    </div>
  );
}
