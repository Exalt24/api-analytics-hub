"use client";

import { useCallback, useEffect, useState } from "react";
import { api, errorText, relativeAge, type StoreDelivery } from "@/lib/api";

const UNREACHED = "Could not reach the server. Check your connection, then try again.";
const REPORT = { sent: "Sent to Meta", skipped: "Not sent", failed: "Failed" } as const;

/** What the stores sent lately, shown once a store has sent anything, so a lost or refused sale report can be seen. */
export function DeliveriesPanel() {
  const [rows, setRows] = useState([] as StoreDelivery[]);
  const [error, setError] = useState(null as string | null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async (asked: boolean) => {
    setBusy(true);
    try {
      setRows((await api.storeDeliveries()).deliveries);
      setError(null);
    } catch (err) {
      // a first read that fails is left to the page's own message, which covers the same server
      if (asked) setError(errorText(err, UNREACHED));
    } finally {
      setBusy(false);
    }
  }, []);

  useEffect(() => {
    void load(false);
  }, [load]);

  if (rows.length === 0) return null;

  return (
    <section aria-labelledby="deliveries-heading">
      <h2 id="deliveries-heading">Store messages</h2>
      <p className="muted small">What your stores sent lately, and whether each sale was reported to Meta.</p>
      <button type="button" className="linkish" disabled={busy} onClick={() => void load(true)}>
        Check again
      </button>
      {error ? (
        <div className="error" role="alert">
          {error}
        </div>
      ) : null}
      <div className="table-wrap" tabIndex={0} role="region" aria-label="Store messages, scrollable">
        <table aria-label="Store messages">
          <thead>
            <tr>
              <th scope="col">Received</th>
              <th scope="col">Store</th>
              <th scope="col">What happened</th>
              <th scope="col">Order</th>
              <th scope="col">Sale report</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row, at) => (
              <tr key={`${row.received_at}-${row.topic}-${at}`}>
                <th scope="row">
                  <time dateTime={row.received_at} title={new Date(row.received_at).toLocaleString()}>
                    {relativeAge(row.received_at)}
                  </time>
                </th>
                <td>{row.store}</td>
                <td>{row.topic}</td>
                <td>{row.order_id ?? "-"}</td>
                <td>
                  {row.conversion ? REPORT[row.conversion] : "-"}
                  {row.conversion_note ? <div className="muted small">{row.conversion_note}</div> : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
