"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { WideTable } from "@/components/WideTable";
import { announce } from "@/lib/announce";
import { api, errorText, relativeAge, type StoreDelivery } from "@/lib/api";
import { useFailure } from "@/lib/failure";

const UNREACHED = "Could not reach the server. Check your connection, then try again.";
const REPORT = { sent: "Sent to Meta", skipped: "Not sent", failed: "Failed" } as const;

/** What the stores sent lately, shown once a store has sent anything, so a lost or refused sale report can be seen. */
/** What each kind of message from a store means. */
const HAPPENED: Record<string, string> = {
  "orders/create": "Order placed",
  "orders/paid": "Order paid",
  "orders/updated": "Order changed",
  "orders/edited": "Order edited",
  "orders/cancelled": "Order cancelled",
  "orders/delete": "Order deleted",
  "refunds/create": "Refund",
  "fulfillments/create": "Order shipped",
  "fulfillments/update": "Shipment changed",
  "app/uninstalled": "App removed",
};

export function DeliveriesPanel() {
  const [rows, setRows] = useState([] as StoreDelivery[]);
  const [error, setError] = useFailure();
  const [busy, setBusy] = useState(false);

  // said beside the button after it was pressed
  const [checked, setChecked] = useState("");
  const running = useRef(false);

  const load = useCallback(async (asked: boolean) => {
    if (running.current) return;
    running.current = true;
    setBusy(true);
    setChecked("");
    try {
      const { deliveries } = await api.storeDeliveries();
      setRows(deliveries);
      setError(null);
      if (asked) {
        const words = `Checked. Store messages listed: ${deliveries.length}.`;
        setChecked(words);
        announce(words);
      }
    } catch (err) {
      // a first read that fails is left to the page's own message, which covers the same server
      if (asked) setError(errorText(err, UNREACHED), true);
    } finally {
      running.current = false;
      setBusy(false);
    }
  }, [setError]);

  useEffect(() => {
    void load(false);
  }, [load]);

  if (rows.length === 0) return null;

  return (
    <section aria-labelledby="deliveries-heading">
      <h2 id="deliveries-heading">Store messages</h2>
      <p className="muted small">What your stores sent lately, and whether each sale was reported to Meta.</p>
      <button type="button" className="linkish" aria-disabled={busy || undefined} onClick={() => void load(true)}>
        Check again
      </button>
      {checked ? <span className="muted small"> {checked}</span> : null}
      {error ? (
        <div className="error" role="alert">
          {error}
        </div>
      ) : null}
      <WideTable label="Store messages, scrollable">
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
                <td>{HAPPENED[row.topic] ?? row.topic}</td>
                <td>{!row.order_id ? "-" : /^\d{9,}$/.test(row.order_id) ? `Shopify id ${row.order_id}` : row.order_id}</td>
                <td>
                  {row.conversion ? REPORT[row.conversion] : "-"}
                  {row.conversion_note ? <div className="muted small">{row.conversion_note}</div> : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </WideTable>
    </section>
  );
}
