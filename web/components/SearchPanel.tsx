"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, errorText, type SearchQueries, type SearchRow } from "@/lib/api";

const UNREACHED = "Could not reach the server. Check your connection, then try again.";

function Rows({ label, rows }: { label: string; rows: SearchRow[] }) {
  return (
    <div className="table-wrap" tabIndex={0} role="region" aria-label={`${label}, scrollable`}>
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
    </div>
  );
}

/** The searches the account was found by, shown once a search property has been synced. */
export function SearchPanel() {
  const [data, setData] = useState(null as SearchQueries | null);
  const [error, setError] = useState(null as string | null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async (like?: string) => {
    setBusy(true);
    try {
      setData(await api.searchQueries(like));
      setError(null);
    } catch (err) {
      // a first read that fails is left to the page's own message, which covers the same server
      if (like) setError(errorText(err, UNREACHED));
    } finally {
      setBusy(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  if (!data || !data.top || data.top.length === 0) return null;

  function find(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const like = String(new FormData(event.currentTarget).get("like") ?? "").trim();
    void load(like || undefined);
  }

  return (
    <section aria-labelledby="search-heading">
      <h2 id="search-heading">Search queries</h2>
      <p className="muted small">The most clicked of the last {data.days} days.</p>
      <form className="signing-form" onSubmit={find}>
        <label className="field">
          Queries like
          <input type="search" name="like" maxLength={300} />
        </label>
        <button type="submit" className="primary" disabled={busy}>
          Find
        </button>
      </form>
      {error ? (
        <div className="error" role="alert">
          {error}
        </div>
      ) : null}
      {data.like ? <Rows label="Queries like yours" rows={data.like} /> : null}
      <Rows label="Most clicked queries" rows={data.top} />
    </section>
  );
}
