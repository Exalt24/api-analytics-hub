"use client";

import { useEffect, useState, type FormEvent } from "react";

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
 * Clicking "use the viewer key" and then Sync now is the fastest way to SEE the
 * role split, because the refusal comes back from the server with its reason.
 */

// A deployment that wants a one-click viewer sign-in sets NEXT_PUBLIC_DEMO_VIEWER_KEY to a viewer key of its own; with it unset (the default) the button is not shown.
// The hosted demo this repo once shipped a key for is offline, so no key is committed any more.
const DEMO_VIEWER_KEY = process.env.NEXT_PUBLIC_DEMO_VIEWER_KEY ?? "";

/** The bounds lib/report/input.ts and lib/inventory/input.ts hold a key to, stated here so they are met before the server refuses. */
const KEY_MIN = 8;
const KEY_MAX = 200;

// COPY-OK: a type in code, not screen text
type Stored = boolean | null;

/** `onSet` gets the key that is now stored, or null after a sign out. `next` is the third step: what to do on this page once signed in. */
export function KeyGate({ onSet, next }: { onSet: (key: string | null) => void; next: string }) {
  const [value, setValue] = useState("");
  // COPY-OK: a type argument in code, not screen text
  const [hasKey, setHasKey] = useState<Stored>(null);
  const [problem, setProblem] = useState("");

  useEffect(() => {
    // Read in an effect, never during render: localStorage does not exist on the
    // server and touching it in the render path is a hydration mismatch.
    setHasKey(Boolean(window.localStorage.getItem("apiKey")));
  }, []);

  function save(key: string) {
    const trimmed = key.trim();
    if (trimmed.length < KEY_MIN) {
      setProblem(`That key is too short. Paste all of it, at least ${KEY_MIN} characters.`);
      return;
    }
    setProblem("");
    window.localStorage.setItem("apiKey", trimmed);
    setValue("");
    setHasKey(true);
    onSet(trimmed);
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    if (value.trim()) save(value);
  }

  function clear() {
    window.localStorage.removeItem("apiKey");
    setHasKey(false);
    onSet(null);
  }

  if (hasKey === null) return null;

  if (hasKey) {
    return (
      <div className="keybar">
        {/* COPY-OK: the dashboard already calls it an API key */}
        <span className="muted">Signed in with an API key.</span>
        <button type="button" className="linkish" onClick={clear}>
          Sign out
        </button>
      </div>
    );
  }

  return (
    <div className="keygate">
      {/* COPY-OK: the dashboard already calls it an API key */}
      <p>This page needs your API key. It decides which account you see.</p>
      <ol className="steps">
        {/* COPY-OK: the dashboard already calls it an API key */}
        <li>Paste your API key. Your account admin has it.</li>
        <li>Press Use key.</li>
        <li>{next}</li>
      </ol>
      <form className="keygate-row" onSubmit={submit} noValidate>
        <input
          type="password"
          placeholder="aah_..."
          value={value}
          maxLength={KEY_MAX}
          onChange={(e) => setValue(e.target.value)}
          aria-label="API key"
        />
        <button type="submit" className="primary" disabled={!value.trim()}>
          Use key
        </button>
        {DEMO_VIEWER_KEY && (
          <button type="button" className="linkish" onClick={() => save(DEMO_VIEWER_KEY)}>
            use the read-only demo key
          </button>
        )}
      </form>
      {problem ? (
        <p className="bad small" role="alert">
          {problem}
        </p>
      ) : null}
      {DEMO_VIEWER_KEY && (
        <p className="muted small">The demo key reads made-up test orders. It cannot start a sync.</p>
      )}
    </div>
  );
}
