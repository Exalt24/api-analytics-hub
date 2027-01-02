"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { useOnePress } from "@/components/OnePress";
import { WideTable } from "@/components/WideTable";
import { announce } from "@/lib/announce";
import { api, errorText, type SearchQueries, type SearchRow } from "@/lib/api";
import { useFailure } from "@/lib/failure";
import { holdPlace } from "@/lib/focus";
import { dayWords } from "@/lib/history";

const UNREACHED = "Could not reach the server. Check your connection, then try again.";

function Rows({ label, rows }: { label: string; rows: SearchRow[] }) {
  return (
    <WideTable label={`${label}, scrollable`} wrap="table-wrap queries">
      <table aria-label={label}>
        <thead>
          <tr>
            <th scope="col">Query</th>
            <th scope="col">Clicks</th>
            <th scope="col">Showings</th>
            <th scope="col">Average position</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.query}>
              <th scope="row">{row.query}</th>
              <td>{row.clicks}</td>
              <td>{row.impressions}</td>
              <td>{row.position ?? "-"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </WideTable>
  );
}

/** The searches the account was found by, shown once a search property has been synced. */
/** `synced` counts the syncs that have ended while the page was open: the queries are read again after each. */
export function SearchPanel({ synced = 0 }: { synced?: number }) {
  const [data, setData] = useState(null as SearchQueries | null);
  const [error, setError] = useFailure();
  const [busy, setBusy] = useState(false);
  const one = useOnePress(busy);
  // the words the second table is the answer to
  const [asked, setAsked] = useState("");
  const running = useRef(false);
  const held = useRef("");

  const load = useCallback(async (like?: string, again?: boolean) => {
    if (running.current) return;
    running.current = true;
    const settle = holdPlace();
    setBusy(true);
    try {
      const answer = await api.searchQueries(like);
      setData(answer);
      setAsked(like ?? "");
      held.current = like ?? "";
      setError(null);
      if (like && !again) announce(answer.like?.length ? `Queries like ${like}: ${answer.like.length}.` : `Nothing like ${like}.`);
    } catch (err) {
      // a first read that fails is left to the page's own message, which covers the same server
      if (like && !again) setError(errorText(err, UNREACHED), true);
    } finally {
      running.current = false;
      setBusy(false);
      settle();
    }
  }, [setError]);

  useEffect(() => {
    void load(held.current || undefined, true);
  }, [load, synced]);

  if (!data || !data.top || data.top.length === 0) return null;

  function find(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const like = String(new FormData(event.currentTarget).get("like") ?? "").trim();
    if (one.turnedAway(`find ${like}`)) return;
    if (like) return void load(like);
    setAsked("");
    held.current = "";
    setData((now) => (now ? { ...now, like: null } : now));
    announce("Showing the most clicked queries.");
  }

  return (
    <section aria-labelledby="search-heading">
      <h2 id="search-heading">Search queries</h2>
      <p className="muted small">{data.since ? `The most clicked since ${dayWords(data.since)}, the first day this key sees.` : `The most clicked of the last ${data.days} days.`}</p>
      <form data-forgets="a search" className="signing-form" onSubmit={find}>
        <label className="field">
          Queries like
          <input type="search" name="like" maxLength={300} />
        </label>
        <button type="submit" className="primary" aria-disabled={busy || undefined}>
          Find
        </button>
      </form>
      {one.note}
      {error ? (
        <div className="error" role="alert">
          {error}
        </div>
      ) : null}
      {data.like && asked ? (
        <>
          <h3 className="sub-heading">Queries like {asked}</h3>
          {data.like.length > 0 ? <Rows label="Queries like yours" rows={data.like} /> : <p className="empty">Nothing like that in your searches.</p>}
        </>
      ) : null}
      <h3 className="sub-heading">Most clicked</h3>
      <Rows label="Most clicked queries" rows={data.top} />
    </section>
  );
}
