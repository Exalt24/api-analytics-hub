"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { loadOrdersAction, moveOrderAction, receiveOrderAction, setExpectedDateAction } from "@/app/inventory/actions";
import { ORDER_ACTION_TEXT, ORDER_STATUS_TEXT } from "@/lib/inventory/format";
import { DAY, type PoFormat } from "@/lib/inventory/input";
import type { OrderView, OrdersResult } from "@/lib/inventory/orders";
import { plural } from "@/lib/messages";
import { withTimeLimit } from "@/lib/time-limit";

/** What a change came to: done, refused by the server, or unanswered, in which case nobody here knows whether it happened. */
type Outcome = "ok" | "refused" | "stale" | "lost";
type Apply = (change: () => Promise<OrdersResult>, done: string, lost: string) => Promise<Outcome>;

type Props = {
  apiKey: string | undefined;
  ready: boolean;
  /** False for a viewer, who reads the orders and changes none. */
  writer: boolean;
  /** Changes when something outside made an order, so the list is read again. */
  reloadToken: number;
  setError: (message: string | undefined, retry?: boolean) => void;
  setNotice: (message: string | undefined) => void;
  onOrders: (orders: OrderView[]) => void;
  /** An order was changed, or a change was refused: what the plan says is still to order may have moved. */
  onChanged: () => void;
  /** Hand over one order as a file or a paste, to send its supplier. */
  onExport: (orderId: string, format: PoFormat) => void;
};

/** The purchase orders of the tenant: what was ordered, where each one stands, when it is expected, and what has arrived. The rules are the database's; this draws the next legal buttons. */
export function PurchaseOrders({ apiKey, ready, writer, reloadToken, setError, setNotice, onOrders, onChanged, onExport }: Props) {
  // COPY-OK: code, not screen text
  const [orders, setOrders] = useState<OrderView[] | undefined>(undefined);
  // The order whose pressed button is gone: its heading takes the focus, even when the card moved to Finished.
  const [focus, setFocus] = useState("");

  const take = useCallback(
    (next: OrderView[]) => {
      setOrders(next);
      onOrders(next);
    },
    [onOrders],
  );

  const load = useCallback(async () => {
    if (!apiKey) {
      setOrders(undefined);
      return;
    }
    try {
      const result = await withTimeLimit(() => loadOrdersAction({ apiKey }));
      if (result.ok) take(result.orders);
      else setError(result.message, result.code === "failed");
    } catch {
      setError("Could not reach the server. Try again.", true);
    }
  }, [apiKey, setError, take]);

  useEffect(() => {
    void load();
  }, [load, reloadToken]);

  /** Run a change, show its refusal or its notice, and take the orders it returns. With no answer the orders are read again. */
  const apply: Apply = async (change, done, lost) => {
    setError(undefined);
    setNotice(undefined);
    try {
      const result = await withTimeLimit(change);
      if (!result.ok) {
        setError(result.message, result.code === "failed");
        // a refusal usually means the screen is behind: it is read again, so only the buttons that are still valid are offered
        await load();
        onChanged();
        return result.code === "stale" ? "stale" : "refused";
      }
      take(result.orders);
      setNotice(done);
      onChanged();
      return "ok";
    } catch {
      setError(lost);
      await load();
      onChanged();
      return "lost";
    }
  };

  if (!orders) return undefined;
  const live = orders.filter((o) => o.status !== "received" && o.status !== "cancelled");
  const closed = orders.filter((o) => o.status === "received" || o.status === "cancelled");
  const card = (o: OrderView) => (
    <OrderCard key={o.id} order={o} apiKey={apiKey} ready={ready} writer={writer} apply={apply} focused={focus === o.id} setFocus={setFocus} onExport={onExport} />
  );

  return (
    <section className="inv-section" aria-labelledby="po-tracking">
      <h2 id="po-tracking">Purchase orders</h2>
      {orders.length === 0 ? (
        <p className="empty">{writer ? "No order was made yet. Create one from a draft above." : "No order was made yet."}</p>
      ) : (
        <>
          <div className="inv-orders inv-placed">{live.map(card)}</div>
          {closed.length > 0 ? (
            <>
              <h3>Finished</h3>
              <div className="inv-orders inv-placed">{closed.map(card)}</div>
            </>
          ) : undefined}
        </>
      )}
    </section>
  );
}

type CardProps = {
  order: OrderView;
  apiKey: string | undefined;
  ready: boolean;
  writer: boolean;
  apply: Apply;
  focused: boolean;
  setFocus: (orderId: string) => void;
  onExport: Props["onExport"];
};

/** The presses that cannot be taken back. Each asks first. */
type Step = "ordered" | "confirmed" | "shipped" | "cancelled" | "receipt";

// COPY-OK: button labels, as code
const STEPS: Record<Step, { name: string; yes: string; no: string; doing: string }> = {
  ordered: { name: "Place", yes: "Yes, place order", no: "Not yet", doing: "Placing order" },
  confirmed: { name: "Confirm", yes: "Yes, mark confirmed", no: "Not yet", doing: "Marking confirmed" },
  shipped: { name: "Mark shipped", yes: "Yes, mark shipped", no: "Not yet", doing: "Marking shipped" },
  cancelled: { name: "Cancel", yes: "Yes, cancel order", no: "Keep order", doing: "Cancelling order" },
  receipt: { name: "Record a receipt for", yes: "Yes, record receipt", no: "Not yet", doing: "Recording receipt" },
};

/** What the press does that cannot be undone. */
function question(step: Step, supplier: string, units: number): string {
  switch (step) {
    case "ordered":
      return `Place this order with ${supplier}? It cannot go back to draft.`;
    case "confirmed":
      return "Mark this order confirmed? It cannot go back to ordered.";
    case "shipped":
      return "Mark this order shipped? It can then no longer be cancelled.";
    case "cancelled":
      return "Cancel this order? It cannot be reopened.";
    case "receipt":
      return `Record ${plural(units, "unit")} as received? This cannot be taken back.`;
  }
}

const EXPORTS: [PoFormat, string][] = [
  ["csv", "CSV"],
  ["xlsx", "Excel"],
  ["sheets", "Copy for Sheets"],
];

function OrderCard({ order, apiKey, ready, writer, apply, focused, setFocus, onExport }: CardProps) {
  const [expected, setExpected] = useState(order.expectedOn ?? "");
  // COPY-OK: code, not screen text
  const [quantities, setQuantities] = useState<Record<number, string>>({});
  const [allowOver, setAllowOver] = useState(false);
  // COPY-OK: code, not screen text
  const [asking, setAsking] = useState<Step | undefined>(undefined);
  // What is in flight, in the words the button shows. One change at a time, so stock is not counted twice.
  const [busy, setBusy] = useState("");
  // COPY-OK: code, not screen text
  const [localError, setLocalError] = useState<string | undefined>(undefined);
  const key = apiKey ?? "";
  const label = order.supplier;
  // COPY-OK: code, not screen text
  const heading = useRef<HTMLHeadingElement>(null);
  // COPY-OK: code, not screen text
  const openers = useRef<Partial<Record<Step, HTMLButtonElement | null>>>({});
  // The step whose question was put away unanswered: its own button takes the focus back.
  // COPY-OK: code, not screen text
  const back = useRef<Step | undefined>(undefined);

  // placing an order gives it a date and a person can change it on the server, so the field follows the order it belongs to
  useEffect(() => {
    setExpected(order.expectedOn ?? "");
  }, [order.expectedOn]);

  useEffect(() => {
    if (!asking && back.current) {
      openers.current[back.current]?.focus();
      back.current = undefined;
    }
  }, [asking]);

  useEffect(() => {
    if (!focused) return;
    heading.current?.focus();
    setFocus("");
  }, [focused, setFocus]);

  function received() {
    return order.lines
      .map((l) => ({ lineId: l.id, quantity: Number(quantities[l.id] ?? "") }))
      .filter((l) => (quantities[l.lineId] ?? "") !== "");
  }

  function ask(step: Step) {
    if (busy) return;
    setLocalError(undefined);
    if (step === "receipt") {
      const lines = received();
      if (lines.length === 0 || lines.some((l) => !Number.isInteger(l.quantity) || l.quantity <= 0)) {
        setLocalError("Enter a whole quantity above 0 on at least one line.");
        return;
      }
    }
    setAsking(step);
  }

  /** Everything still open, as one receipt: the boxes are filled and the usual question is asked. */
  function receiveAll() {
    if (busy) return;
    setLocalError(undefined);
    setQuantities(Object.fromEntries(order.lines.filter((l) => l.open > 0).map((l) => [l.id, String(l.open)])));
    setAsking("receipt");
  }

  function putAway() {
    if (busy) return;
    back.current = asking;
    setAsking(undefined);
  }

  async function confirm(step: Step) {
    if (!apiKey || busy) return;
    setBusy(STEPS[step].doing);
    if (step === "receipt") {
      const outcome = await apply(
        () => receiveOrderAction({ apiKey: key, orderId: order.id, lines: received().map((l) => ({ ...l, received: order.lines.find((x) => x.id === l.lineId)?.received ?? 0 })), allowOver }),
        `${label}: receipt recorded.`,
        "No answer came back. Check the Received column before entering the receipt again.",
      );
      // cleared after a lost or an out of date answer too: quantities left in the boxes are one press from counting the same stock twice
      if (outcome !== "refused") setQuantities({});
    } else {
      await apply(
        () => moveOrderAction({ apiKey: key, orderId: order.id, to: step }),
        `${label}: ${ORDER_STATUS_TEXT[step].toLowerCase()}.`,
        "No answer came back. Check the order's status before pressing again.",
      );
    }
    setBusy("");
    setAsking(undefined);
    setFocus(order.id);
  }

  async function saveDate() {
    if (busy) return;
    setLocalError(undefined);
    if (!DAY.test(expected)) {
      setLocalError("Use a date like 2026-12-01");
      return;
    }
    setBusy("Saving date");
    await apply(
      () => setExpectedDateAction({ apiKey: key, orderId: order.id, expectedOn: expected }),
      `${label}: expected ${expected}.`,
      "No answer came back. Check the order's expected date before saving again.",
    );
    setBusy("");
  }

  // COPY-OK: code, not screen text
  const steps = order.nextStatuses.filter((to): to is "ordered" | "confirmed" | "shipped" | "cancelled" => to !== "draft" && to !== "partly_received" && to !== "received");
  const units = received().reduce((sum, l) => sum + l.quantity, 0);

  return (
    <div className="inv-order" data-testid={`order-${order.id}`}>
      <h3 ref={heading} tabIndex={-1}>
        {order.supplier} <span className={`inv-tag po-${order.status}`}>{ORDER_STATUS_TEXT[order.status]}</span>
        {order.late ? <span className="inv-tag short"> Late</span> : undefined}
      </h3>
      <div className="muted">
        {order.orderedOn ? `Ordered ${order.orderedOn}` : "Not placed yet"}
        {order.expectedOn ? `, expected ${order.expectedOn}` : ""}
        {order.total ? `, ${order.total}` : ""}
      </div>
      <div className="table-wrap" tabIndex={0} role="region" aria-label={`Lines ordered from ${label}, scrollable`}>
        <table>
          <thead>
            <tr>
              <th>Line</th>
              <th>Ordered</th>
              <th>Received</th>
              <th>Open</th>
              {writer && order.canReceive ? <th>Receive</th> : undefined}
            </tr>
          </thead>
          <tbody>
            {order.lines.map((l) => (
              <tr key={l.id}>
                <td>
                  {l.description}
                  {l.sku ? <span className="muted"> {l.sku}</span> : undefined}
                </td>
                <td data-label="Ordered">{l.ordered}</td>
                <td data-label="Received">
                  {l.received}
                  {l.overReceived ? <span className="muted"> accepted over</span> : undefined}
                </td>
                <td data-label="Open">{l.open}</td>
                {writer && order.canReceive ? (
                  <td data-label="Receive">
                    <input
                      className="inv-qty"
                      inputMode="numeric"
                      aria-label={`Received for ${l.sku ?? l.description}`}
                      value={quantities[l.id] ?? ""}
                      disabled={busy !== ""}
                      onChange={(e) => setQuantities({ ...quantities, [l.id]: e.target.value })}
                    />
                  </td>
                ) : undefined}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {order.linesWithoutCost > 0 ? <p className="inv-note">{plural(order.linesWithoutCost, "line")} without a unit cost, left out of the total.</p> : undefined}
      {writer && order.canReceive ? <p className="inv-note">Receive whole numbers, from 1 to 1,000,000.</p> : undefined}
      {localError ? (
        <p className="inv-note" role="alert">
          {localError}
        </p>
      ) : undefined}
      {writer ? (
        <div className="inv-actions">
          {steps.map((to) =>
            asking === to ? undefined : (
              <button
                key={to}
                ref={(el) => {
                  openers.current[to] = el;
                }}
                type="button"
                disabled={!ready}
                aria-disabled={busy !== "" || undefined}
                // two orders can be open, so the cancel buttons are told apart by name
                aria-label={to === "cancelled" ? `Cancel order for ${label}` : undefined}
                onClick={() => ask(to)}
              >
                {ORDER_ACTION_TEXT[to]}
              </button>
            ),
          )}
          {order.canReceive ? (
            <>
              {asking === "receipt" ? undefined : (
                <button
                  ref={(el) => {
                    openers.current.receipt = el;
                  }}
                  type="button"
                  disabled={!ready}
                  aria-disabled={busy !== "" || undefined}
                  onClick={() => ask("receipt")}
                >
                  Record receipt
                </button>
              )}
              {asking === "receipt" || order.openUnits === 0 ? undefined : (
                <button type="button" disabled={!ready} aria-disabled={busy !== "" || undefined} onClick={receiveAll}>
                  Receive all open
                </button>
              )}
              <label className="inv-check">
                <input type="checkbox" checked={allowOver} onChange={(e) => setAllowOver(e.target.checked)} /> Accept more than ordered
              </label>
            </>
          ) : undefined}
        </div>
      ) : undefined}
      {asking ? (
        <div
          className="inv-ask"
          role="alertdialog"
          aria-label={`${STEPS[asking].name} the order from ${label}`}
          aria-describedby={`ask-${order.id}`}
          onKeyDown={(e) => (e.key === "Escape" ? putAway() : undefined)}
        >
          {/* COPY-OK: the consequence, said before the press that cannot be undone */}
          <p id={`ask-${order.id}`}>{question(asking, label, units)}</p>
          <div className="inv-actions">
            <button type="button" autoFocus aria-disabled={busy !== "" || undefined} onClick={putAway}>
              {STEPS[asking].no}
            </button>
            <button type="button" className={asking === "cancelled" ? "bad" : undefined} disabled={!ready} aria-disabled={busy !== "" || undefined} onClick={() => void confirm(asking)}>
              {busy || STEPS[asking].yes}
            </button>
          </div>
        </div>
      ) : undefined}
      <div className="inv-actions">
        {EXPORTS.map(([format, name]) => (
          <button key={format} type="button" disabled={!ready} aria-label={`Order from ${label}: ${name}`} onClick={() => onExport(order.id, format)}>
            {name}
          </button>
        ))}
      </div>
      {writer && order.canReceive ? (
        <div className="inv-actions">
          <label className="inv-check">
            Expected date
            <input type="date" aria-label={`Expected date for ${label}`} value={expected} onChange={(e) => setExpected(e.target.value)} />
          </label>
          <button type="button" disabled={!ready} aria-disabled={busy !== "" || undefined} onClick={() => void saveDate()}>
            {busy === "Saving date" ? "Saving date" : "Save date"}
          </button>
        </div>
      ) : undefined}
    </div>
  );
}
