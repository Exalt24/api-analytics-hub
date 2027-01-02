"use client";

import { useCallback, useEffect, useRef, useState, type KeyboardEvent } from "react";
import { useOnePress } from "@/components/OnePress";
import { WideTable } from "@/components/WideTable";
import { correctReceiptAction, editOrderAction, loadOrdersAction, moveOrderAction, receiveOrderAction, setExpectedDateAction } from "@/app/inventory/actions";
import { ORDER_ACTION_TEXT, ORDER_STATUS_TEXT } from "@/lib/inventory/format";
import { DAY, orderRef, type PoFormat } from "@/lib/inventory/input";
import type { OrderView, OrdersResult } from "@/lib/inventory/orders";
import { orderSeen } from "@/lib/inventory/seen";
import { plural, UNFINISHED_DATE } from "@/lib/messages";
import { withTimeLimit } from "@/lib/time-limit";
import { focusOn, holdPlace, intoView } from "@/lib/focus";
import { draft, dropDraft, redraft, useKept } from "@/lib/drafts";
import { useLateWrites } from "@/lib/late";

/** What a change came to: done, refused by the server, or unanswered, in which case nobody here knows whether it happened. */
type Outcome = "ok" | "refused" | "stale" | "lost";
/** `done` may depend on whether the plan was worked out again after the change. */
type Apply = (change: () => Promise<OrdersResult>, done: string | ((replanned?: boolean) => string), lost: string) => Promise<Outcome>;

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
  /** A draft's quantities were typed and not saved, or no longer are: no file may be made for that supplier meanwhile. */
  onUnsaved?: (supplier: string, unsaved: boolean) => void;
  /** False for a key whose downloads are off, which is handed no order to send. */
  mayExport?: boolean;
};

/** The purchase orders of the tenant: what was ordered, where each one stands, when it is expected, and what has arrived. The rules are the database's; this draws the next legal buttons. */
export function PurchaseOrders({ apiKey, ready, writer, reloadToken, setError, setNotice, onOrders, onChanged, onExport, onUnsaved, mayExport = true }: Props) {
  // COPY-OK: code, not screen text
  const [orders, setOrders] = useState<OrderView[] | undefined>(undefined);
  // True when the last read of the list failed, so what is shown, if anything, may be behind.
  const [unread, setUnread] = useState(false);
  // The order whose pressed button is gone: its heading takes the focus, even when the card moved to Finished.
  const [focus, setFocus] = useState("");

  const take = useCallback(
    (next: OrderView[]) => {
      setOrders(next);
      setUnread(false);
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
      else {
        setUnread(true);
        setError(result.message, result.code === "failed");
      }
    } catch {
      setUnread(true);
      setError("Could not reach the server. Try again.", true);
    }
  }, [apiKey, setError, take]);
  useLateWrites(load);

  useEffect(() => {
    void load();
  }, [load, reloadToken]);

  // the list leaves the page with the plan, at a change of key: an answer that arrives after that is dropped
  const here = useRef(true);
  useEffect(() => {
    here.current = true;
    return () => {
      here.current = false;
    };
  }, []);

  /** Run a change, show its refusal or its notice, and take the orders it returns. With no answer the orders are read again. */
  const apply: Apply = async (change, done, lost) => {
    const settle = holdPlace();
    setError(undefined);
    setNotice(undefined);
    try {
      const result = await withTimeLimit(change);
      if (!here.current) return "lost";
      if (!result.ok) {
        setError(result.message, result.code === "failed");
        // a refusal usually means the screen is behind: it is read again, so only the buttons that are still valid are offered
        await load();
        onChanged();
        return result.code === "stale" ? "stale" : "refused";
      }
      take(result.orders);
      setNotice(typeof done === "string" ? done : done(result.replanned));
      onChanged();
      return "ok";
    } catch {
      if (!here.current) return "lost";
      setError(lost);
      await load();
      onChanged();
      return "lost";
    } finally {
      settle();
    }
  };

  const readAgain = unread ? (
    <p className="inv-note bad">
      {orders ? "The list could not be read again and may be out of date." : "The orders could not be loaded, so no new order is offered."}{" "}
      <button
        type="button"
        className="linkish"
        aria-label="Try again to load the purchase orders"
        onClick={() => {
          setError(undefined);
          void load();
        }}
      >
        Try again
      </button>
    </p>
  ) : undefined;
  if (!orders)
    return unread ? (
      <section className="inv-section" aria-labelledby="po-tracking">
        <h2 id="po-tracking">Purchase orders</h2>
        {readAgain}
      </section>
    ) : undefined;
  const live = orders.filter((o) => o.status !== "received" && o.status !== "cancelled");
  const closed = orders.filter((o) => o.status === "received" || o.status === "cancelled");
  const which = (o: OrderView) => {
    const same = orders.filter((other) => other.supplier === o.supplier);
    return same.length > 1 ? `order ${same.indexOf(o) + 1} of ${same.length}, ${ORDER_STATUS_TEXT[o.status].toLowerCase()}` : undefined;
  };
  const card = (o: OrderView) => (
    <OrderCard key={o.id} which={which(o)} order={o} apiKey={apiKey} ready={ready} writer={writer} apply={apply} focused={focus === o.id} setFocus={setFocus} onExport={onExport} onUnsaved={onUnsaved} mayExport={mayExport} />
  );

  return (
    <section className="inv-section" aria-labelledby="po-tracking">
      <h2 id="po-tracking">Purchase orders</h2>
      {readAgain}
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
  /** Said in its button names when the supplier has several orders. */
  which?: string;
  order: OrderView;
  apiKey: string | undefined;
  ready: boolean;
  writer: boolean;
  apply: Apply;
  focused: boolean;
  setFocus: (orderId: string) => void;
  onExport: Props["onExport"];
  onUnsaved: Props["onUnsaved"];
  mayExport: boolean;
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

/** The lines of a draft a supplier would refuse or re-price: under its minimum, or not in whole packs. */
export function supplierRules(lines: readonly OrderView["lines"][number][]): string {
  return lines
    .map((l) => {
      const broken = [
        ...(l.ordered < (l.moq ?? 1) ? [`under the minimum of ${l.moq}`] : []),
        ...((l.packSize ?? 1) > 1 && l.ordered % (l.packSize ?? 1) !== 0 ? [`not in whole packs of ${l.packSize}`] : []),
      ];
      return broken.length === 0 ? "" : `${l.sku ?? l.description}: ${l.ordered} is ${broken.join(" and ")}.`;
    })
    .filter(Boolean)
    .join(" ");
}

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
      return `Record ${plural(units, "unit")} as received?`;
  }
}

const EXPORTS: [PoFormat, string][] = [
  ["csv", "CSV"],
  ["xlsx", "Excel"],
  ["sheets", "Copy for Sheets"],
];

function OrderCard({ which, order, apiKey, ready, writer, apply, focused, setFocus, onExport, onUnsaved, mayExport }: CardProps) {
  const [expected, setExpected] = useState(order.expectedOn ?? "");
  // a date filled in only in part reads as empty: the box itself is asked
  const dateBox = useRef<HTMLInputElement>(null);
  // COPY-OK: code, not screen text
  const [quantities, setQuantities, holdQuantities] = useKept<Record<number, string>>(`receive-${order.id}`, {});
  // the Received count each of those was typed against, which goes with it: the count on screen may be a newer one
  // COPY-OK: code, not screen text
  const [typedOn, setTypedOn] = useKept<Record<number, number>>(`receive-seen-${order.id}`, {});
  const [allowOver, setAllowOver] = useState(false);
  // COPY-OK: code, not screen text
  const [asking, setAsking] = useState<Step | undefined>(undefined);
  // What is in flight, in the words the button shows. One change at a time, so stock is not counted twice.
  const [busy, setBusy] = useState("");
  const one = useOnePress(busy !== "");
  // the sentence that refuses, and the box it is about: a line of the receipt, or the expected date
  // new quantities typed into a draft, by line
  // COPY-OK: code, not screen text
  const [edits, setEdits, holdEdits] = useKept<Record<number, string>>(`ordered-${order.id}`, {});
  // and the quantity each of those was typed against
  // COPY-OK: code, not screen text
  const [editedOn, setEditedOn] = useKept<Record<number, number>>(`ordered-seen-${order.id}`, {});
  const editable = writer && order.status === "draft";
  // COPY-OK: code, not screen text
  const [localError, setRefusal] = useState<{ box: number | "date" | `back-${number}`; text: string; time: number } | undefined>(undefined);
  // numbered, so that the same sentence said again is a new line and is read out again
  const refusals = useRef(0);
  const setLocalError = (refusal: { box: number | "date" | `back-${number}`; text: string } | undefined) => setRefusal(refusal && { ...refusal, time: ++refusals.current });
  const card = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!localError) return;
    // COPY-OK: a selector in code, not screen text
    focusOn(card.current?.querySelector<HTMLInputElement>('input[aria-invalid="true"]'));
    // COPY-OK: a selector in code, not screen text
    intoView(card.current?.querySelector('[id^="refused-"]'));
  }, [localError]);
  const marks = (box: number | "date" | `back-${number}`) => (localError?.box === box ? { "aria-invalid": true, "aria-describedby": `refused-${order.id}` } : {});
  const key = apiKey ?? "";
  const label = order.supplier;
  // what a download button is named for: with several orders from one supplier, which one of them
  const file = which ? `${label}, ${which}` : label;
  // and what every other control of this order is named for
  const named = (what: string) => (which ? `${what}, ${which}` : what);
  // COPY-OK: code, not screen text
  const heading = useRef<HTMLHeadingElement>(null);
  // COPY-OK: code, not screen text
  const openers = useRef<Record<string, HTMLButtonElement | null>>({});
  // the draft line whose removal is being asked about
  // COPY-OK: code, not screen text
  const [dropping, setDropping] = useState<OrderView["lines"][number] | undefined>(undefined);
  // what the Receive boxes held before "Receive all open" filled them
  const before = useRef<{ quantities: Record<number, string>; typedOn: Record<number, number> } | null>(null);
  // The step whose question was put away unanswered: its own button takes the focus back.
  // COPY-OK: code, not screen text
  const back = useRef<string | undefined>(undefined);

  // placing an order gives it a date and a person can change it on the server, so the field follows the order it belongs to
  useEffect(() => {
    setExpected(order.expectedOn ?? "");
  }, [order.expectedOn]);

  useEffect(() => {
    if (!asking && !dropping && back.current) {
      // pressing it again only asks the question again
      focusOn(openers.current[back.current], true);
      back.current = undefined;
    }
  }, [asking, dropping]);

  useEffect(() => {
    if (!focused) return;
    focusOn(heading.current);
    setFocus("");
  }, [focused, setFocus]);

  function received() {
    return order.lines
      .map((l) => ({ lineId: l.id, quantity: Number(quantities[l.id] ?? "") }))
      .filter((l) => (quantities[l.lineId] ?? "") !== "");
  }

  /** The boxes of a draft that no longer hold what is stored. */
  const changed = () => order.lines.filter((l) => edits[l.id] !== undefined && edits[l.id].trim() !== String(l.ordered));

  const unsaved = editable && changed().length > 0;
  /** Lines whose record moved under what is typed: sending it is refused, and it is said before anyone presses. */
  const movedDraft = editable ? changed().filter((l) => (editedOn[l.id] ?? l.ordered) !== l.ordered) : [];
  const movedReceipt = writer && order.canReceive ? order.lines.filter((l) => (quantities[l.id] ?? "") !== "" && (typedOn[l.id] ?? l.received) !== l.received) : [];
  const supplier = order.supplier;
  useEffect(() => {
    if (!unsaved) return;
    onUnsaved?.(supplier, true);
    return () => onUnsaved?.(supplier, false);
  }, [unsaved, supplier, onUnsaved]);

  const broken = supplierRules(order.lines);

  /** A file of this order holds what is stored: with other numbers on screen it is refused, as placing it is. */
  function exportIt(format: PoFormat) {
    setLocalError(undefined);
    if (unsaved) return setLocalError({ box: changed()[0].id, text: "Save the quantities first, or put them back." });
    onExport(order.id, format);
  }

  /** Enter in a box presses the button the box belongs to. */
  const onEnter = (press: () => void) => (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key !== "Enter") return;
    event.preventDefault();
    press();
  };

  async function saveQuantities() {
    if (one.turnedAway("save " + JSON.stringify(edits))) return;
    setLocalError(undefined);
    const lines = changed().map((l) => ({ lineId: l.id, quantity: Number(edits[l.id].trim() || "0"), seen: editedOn[l.id] ?? l.ordered }));
    const wrong = lines.find((l) => !Number.isInteger(l.quantity) || l.quantity < 1 || l.quantity > 1_000_000);
    if (lines.length === 0) return setLocalError({ box: order.lines[0].id, text: "Change a quantity first." });
    // COPY-OK: two short sentences, the second says what to press
    if (wrong) return setLocalError({ box: wrong.lineId, text: `Enter a whole quantity from 1 to 1,000,000.${order.lines.length > 1 ? " To drop a line, press Remove." : ""}` });
    await edit("Saving", lines, `${label}: quantities saved.`);
  }

  async function removeLine(line: OrderView["lines"][number]) {
    if (one.turnedAway(`remove ${line.id}`)) return;
    setLocalError(undefined);
    await edit("Removing", [{ lineId: line.id, quantity: 0, seen: line.ordered }], `${label}: ${line.sku ?? line.description} removed. Cancel the order and make it again to get it back.`);
    setDropping(undefined);
  }

  function askToDrop(line: OrderView["lines"][number]) {
    if (one.turnedAway(`drop ${line.id}`)) return;
    setLocalError(undefined);
    setAsking(undefined);
    setDropping(line);
  }

  function keepLine() {
    if (!dropping || one.turnedAway("keep")) return;
    back.current = `drop-${dropping.id}`;
    setDropping(undefined);
  }

  async function edit(doing: string, lines: { lineId: number; quantity: number; seen: number }[], done: string) {
    if (!apiKey) return;
    setBusy(doing);
    const again = holdEdits();
    const outcome = await apply(() => editOrderAction({ apiKey: key, orderId: order.id, lines }), done, "No answer came back. Check the quantities before changing them again.");
    // only what was sent is taken out of the boxes: a quantity typed on another line and not saved stays
    if (outcome === "refused") again();
    else setEdits((typed) => Object.fromEntries(Object.entries(typed).filter(([id]) => !lines.some((l) => l.lineId === Number(id)))));
    setBusy("");
    setFocus(order.id);
  }

  /** Says why the receipt typed cannot be recorded, and marks the box it is about. */
  function receiptRefused(): boolean {
    const lines = received();
    const wrong = lines.find((l) => !Number.isInteger(l.quantity) || l.quantity <= 0);
    if (lines.length === 0 || wrong) {
      setLocalError({ box: wrong?.lineId ?? (order.lines.find((l) => l.open > 0) ?? order.lines[0]).id, text: "Enter a whole quantity above 0 on at least one line." });
      return true;
    }
    // the database refuses this too: said here, the box it is about can be marked and the way through named
    for (const { lineId, quantity } of allowOver ? [] : lines) {
      const line = order.lines.find((l) => l.id === lineId);
      if (!line || line.received + quantity <= line.ordered) continue;
      setLocalError({
        box: lineId,
        text: `${line.sku ?? line.description} has ${line.open} still to come, so ${quantity} is too many. To record it anyway, tick "Accept more than ordered" and press Record receipt again.`,
      });
      return true;
    }
    return false;
  }

  function ask(step: Step) {
    if (one.turnedAway(`ask ${step}`)) return;
    setLocalError(undefined);
    // an order is placed with what is on screen, never with quantities typed and not saved
    if (step === "ordered" && editable && changed().length > 0) return setLocalError({ box: changed()[0].id, text: "Save the quantities first, or put them back." });
    if (step === "receipt" && receiptRefused()) return;
    setDropping(undefined);
    setAsking(step);
  }

  /** Everything still open, as one receipt: the boxes are filled and the usual question is asked. */
  function receiveAll() {
    if (one.turnedAway("receive all")) return;
    setLocalError(undefined);
    before.current = { quantities, typedOn };
    setTypedOn(Object.fromEntries(order.lines.map((l) => [l.id, l.received])));
    setQuantities(Object.fromEntries(order.lines.filter((l) => l.open > 0).map((l) => [l.id, String(l.open)])));
    setDropping(undefined);
    setAsking("receipt");
  }

  function putAway() {
    if (one.turnedAway("put away")) return;
    back.current = asking;
    // backed out of "Receive all open": the boxes go back too, so that one line typed over is not recorded with all the others
    if (asking === "receipt" && before.current) {
      setQuantities(before.current.quantities);
      setTypedOn(before.current.typedOn);
      back.current = "all";
      before.current = null;
    }
    setAsking(undefined);
  }

  async function confirm(step: Step) {
    if (!apiKey || one.turnedAway(`confirm ${step}`)) return;
    // the boxes stay open while the question stands, so what is in them now is checked again
    if (step === "receipt" && receiptRefused()) return setAsking(undefined);
    before.current = null;
    setLocalError(undefined);
    setBusy(STEPS[step].doing);
    if (step === "receipt") {
      const again = holdQuantities();
      const outcome = await apply(
        () => receiveOrderAction({ apiKey: key, orderId: order.id, lines: received().map((l) => ({ ...l, received: typedOn[l.lineId] ?? order.lines.find((x) => x.id === l.lineId)?.received ?? 0 })), allowOver }),
        `${label}: receipt recorded. Press Recalculate plan to update the run-out dates and suggested quantities.`,
        "No answer came back. Check the Received column before entering the receipt again.",
      );
      // cleared after a lost or an out of date answer too: quantities left in the boxes are one press from counting the same stock twice
      if (outcome !== "refused") {
        setQuantities({});
        // the override was for this receipt: left ticked, the next slip of the finger would go through without a word
        setAllowOver(false);
      } else again();
    } else {
      // a placed order may be one the plan counts on, so its suggestions can be short until it is worked out again
      const next = (replanned?: boolean) =>
        replanned ? " The plan is recalculated without it." : step === "cancelled" && order.status !== "draft" ? " Press Recalculate plan to update the suggested quantities." : "";
      await apply(
        () => moveOrderAction({ apiKey: key, orderId: order.id, to: step, seen: orderSeen(order) }),
        (replanned) => `${label}: ${ORDER_STATUS_TEXT[step].toLowerCase()}.${next(replanned)}`,
        "No answer came back. Check the order's status before pressing again.",
      );
    }
    setBusy("");
    setAsking(undefined);
    setFocus(order.id);
  }

  /** Units recorded on the wrong line, or counted twice, come off again. True when they did. */
  async function takeBack(line: OrderView["lines"][number], typed: string): Promise<boolean> {
    if (!apiKey || one.turnedAway(`take back ${line.id} ${typed}`)) return false;
    setLocalError(undefined);
    const quantity = Number(typed.trim());
    if (!Number.isInteger(quantity) || quantity < 1 || quantity > line.received) {
      setLocalError({ box: `back-${line.id}`, text: `Take back from 1 to ${line.received} of ${line.sku ?? line.description}.` });
      return false;
    }
    setBusy("Correcting");
    const outcome = await apply(
      () => correctReceiptAction({ apiKey: key, orderId: order.id, lineId: line.id, quantity, received: line.received }),
      (replanned) =>
        `${file}: ${plural(quantity, "unit")} of ${line.sku ?? line.description} taken back.${replanned ? " The plan is recalculated without them." : " Press Recalculate plan to update the suggested quantities."}`,
      "No answer came back. Check the Received column before correcting again.",
    );
    // their own correction moved the count, which is no reason to refuse what they had typed for this line
    if (outcome === "ok") setTypedOn(({ [line.id]: _, ...rest }) => rest);
    setBusy("");
    setFocus(order.id);
    return outcome !== "refused";
  }

  async function saveDate() {
    if (one.turnedAway(`date ${expected}`)) return;
    setLocalError(undefined);
    if (dateBox.current?.validity.badInput) return setLocalError({ box: "date", text: UNFINISHED_DATE });
    if (!DAY.test(expected)) {
      setLocalError({ box: "date", text: "Choose the date." });
      return;
    }
    if (order.orderedOn && expected < order.orderedOn) return setLocalError({ box: "date", text: "The expected date cannot be before the order date." });
    setBusy("Saving date");
    await apply(
      () => setExpectedDateAction({ apiKey: key, orderId: order.id, expectedOn: expected, seen: orderSeen(order) }),
      `${label}: expected ${expected}. Press Recalculate plan to update the run-out dates and suggested quantities.`,
      "No answer came back. Check the order's expected date before saving again.",
    );
    setBusy("");
  }

  // COPY-OK: code, not screen text
  const cancelled = order.status === "cancelled";
  // once an order has ended, the day it did stands where the expected date stood
  const ended = cancelled || order.status === "received" ? `${ORDER_STATUS_TEXT[order.status]}${order.closedOn ? ` ${order.closedOn}` : ""}` : "";
  const steps = order.nextStatuses.filter((to): to is "ordered" | "confirmed" | "shipped" | "cancelled" => to !== "draft" && to !== "partly_received" && to !== "received");
  const units = received().reduce((sum, l) => sum + l.quantity, 0);

  return (
    <div ref={card} className="inv-order" data-testid={`order-${order.id}`}>
      <h3 ref={heading} tabIndex={-1}>
        {order.supplier} <span className={`inv-tag po-${order.status}`}>{ORDER_STATUS_TEXT[order.status]}</span>
        {order.late ? <span className="inv-tag short"> Late</span> : undefined}
      </h3>
      <div className="muted">
        {/* the name the owner and the supplier both use, on the card and in the files */}
        Order {orderRef(order.id)}. {order.orderedOn ? `Ordered ${order.orderedOn}` : cancelled ? "Never placed" : "Not placed yet"}
        {ended ? `. ${ended}` : order.expectedOn ? `, expected ${order.expectedOn}` : ""}
        {order.total ? `, ${order.total}` : ""}
      </div>
      <WideTable label={`Lines ordered from ${file}, scrollable`}>
        <table>
          <thead>
            <tr>
              <th>Line</th>
              <th>{order.status === "draft" ? "To order" : "Ordered"}</th>
              <th>Received</th>
              <th>{cancelled ? "Not coming" : "Open"}</th>
              {writer && order.canReceive ? <th>Receive</th> : undefined}
            </tr>
          </thead>
          <tbody>
            {order.lines.map((l) => (
              <tr key={l.id}>
                <th scope="row">
                  {l.description}
                  {l.sku ? <span className="muted"> {l.sku}</span> : undefined}
                  {l.gone ? <div className="bad small">No longer in the store.</div> : undefined}
                </th>
                <td data-label={order.status === "draft" ? "To order" : "Ordered"}>
                  {editable ? (
                    <>
                      <input
                        className="inv-qty"
                        inputMode="numeric"
                        aria-label={named(`Quantity of ${l.sku ?? l.description} to order`)}
                        value={edits[l.id] ?? String(l.ordered)}
                        readOnly={busy !== ""}
                        onChange={(e) => {
                          setLocalError(undefined); // what was refused is not what the boxes hold now
                          setEdits({ ...edits, [l.id]: e.target.value });
                          setEditedOn({ ...editedOn, [l.id]: l.ordered });
                        }}
                        onKeyDown={onEnter(() => void saveQuantities())}
                        {...marks(l.id)}
                      />
                      {order.lines.length > 1 ? (
                        <button
                          ref={(el) => {
                            openers.current[`drop-${l.id}`] = el;
                          }}
                          type="button"
                          className="linkish inv-drop"
                          disabled={!ready}
                          aria-disabled={busy !== "" || undefined}
                          aria-label={named(`Remove ${l.sku ?? l.description} from the draft`)}
                          onClick={() => askToDrop(l)}
                        >
                          Remove
                        </button>
                      ) : undefined}
                    </>
                  ) : (
                    l.ordered
                  )}
                </td>
                <td data-label="Received">
                  {l.received}
                  {l.overReceived ? <span className="muted"> accepted over</span> : undefined}
                  {writer && l.received > 0 && order.status !== "cancelled" ? (
                    <details className="ask">
                      <summary aria-label={named(`Correct the received count of ${l.sku ?? l.description}`)}>Correct</summary>
                      <form
                        ref={draft(`back-${l.id}`)}
                        onSubmit={(e) => {
                          e.preventDefault();
                          const form = e.currentTarget;
                          dropDraft(form);
                          void takeBack(l, String(new FormData(form).get("back") ?? "")).then((done) => (done ? form.reset() : redraft(form)));
                        }}
                        noValidate
                      >
                        <label>
                          Units to take back <input className="inv-qty" name="back" inputMode="numeric" autoComplete="off" {...marks(`back-${l.id}`)} />
                        </label>
                        <button type="submit" className="linkish" disabled={!ready} aria-disabled={busy !== "" || undefined}>
                          Take back
                        </button>
                      </form>
                    </details>
                  ) : undefined}
                </td>
                <td data-label={cancelled ? "Not coming" : "Open"}>{l.open}</td>
                {writer && order.canReceive ? (
                  <td data-label="Receive">
                    <input
                      className="inv-qty"
                      inputMode="numeric"
                      aria-label={named(`Received for ${l.sku ?? l.description}`)}
                      value={quantities[l.id] ?? ""}
                      readOnly={busy !== ""}
                      onChange={(e) => {
                        setQuantities({ ...quantities, [l.id]: e.target.value });
                        setTypedOn({ ...typedOn, [l.id]: l.received });
                      }}
                      onKeyDown={onEnter(() => ask("receipt"))}
                      {...marks(l.id)}
                    />
                  </td>
                ) : undefined}
              </tr>
            ))}
          </tbody>
        </table>
      </WideTable>
      {order.linesWithoutCost > 0 ? <p className="inv-note">{plural(order.linesWithoutCost, "line")} without a unit cost, left out of the total.</p> : undefined}
      {writer && order.canReceive ? <p className="inv-note">Receive whole numbers, from 1 to 1,000,000.</p> : undefined}
      {editable ? <p className="inv-note">{unsaved ? "Not saved yet. " : ""}A draft can still be changed. Save new quantities before you place the order.</p> : undefined}
      {movedDraft.map((l) => (
        <p className="inv-note bad" key={l.id}>
          {l.sku ?? l.description} was changed by someone else since you typed here. It is now {l.ordered}.
        </p>
      ))}
      {movedReceipt.map((l) => (
        <p className="inv-note bad" key={l.id}>
          Received for {l.sku ?? l.description} has changed since you typed here. It is now {l.received}.
        </p>
      ))}
      {one.note}
      {localError ? (
        <p className="inv-note bad" role="alert" id={`refused-${order.id}`} key={localError.time}>
          {localError.text}
        </p>
      ) : undefined}
      {writer ? (
        <div className="inv-actions">
          {editable ? (
            <button type="button" disabled={!ready} aria-disabled={busy !== "" || undefined} aria-label={which ? `Save quantities, order from ${file}` : undefined} onClick={() => void saveQuantities()}>
              {busy === "Saving" ? "Saving" : "Save quantities"}
            </button>
          ) : undefined}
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
                aria-label={to === "cancelled" ? `Cancel order for ${file}` : which ? `${ORDER_ACTION_TEXT[to]}, order from ${file}` : undefined}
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
                  aria-label={which ? `Record receipt, order from ${file}` : undefined}
                  onClick={() => ask("receipt")}
                >
                  Record receipt
                </button>
              )}
              {asking === "receipt" || order.openUnits === 0 ? undefined : (
                <button
                  ref={(el) => {
                    openers.current.all = el;
                  }}
                  type="button"
                  disabled={!ready}
                  aria-disabled={busy !== "" || undefined}
                  aria-label={which ? `Receive all open, order from ${file}` : undefined}
                  onClick={receiveAll}
                >
                  Receive all open
                </button>
              )}
              <label className="inv-check">
                <input
                  type="checkbox"
                  checked={allowOver}
                  onChange={(e) => {
                    setAllowOver(e.target.checked);
                    setLocalError(undefined);
                  }}
                />{" "}
                Accept more than ordered
              </label>
            </>
          ) : undefined}
        </div>
      ) : undefined}
      {order.status === "draft" && broken && !asking ? <p className="bad small">{broken}</p> : undefined}
      {dropping ? (
        // a new node for each line asked about, so that its safe answer takes the focus again
        <div key={dropping.id} className="inv-ask" role="alertdialog" aria-label={`Remove a line from the order to ${label}`} aria-describedby={`drop-${order.id}`} onKeyDown={(e) => (e.key === "Escape" ? keepLine() : undefined)}>
          <p id={`drop-${order.id}`}>
            Remove {dropping.sku ?? dropping.description} from the draft? To get it back, cancel the order and make it again.
          </p>
          <div className="inv-actions">
            <button type="button" autoFocus data-again-safe aria-disabled={busy !== "" || undefined} onClick={keepLine}>
              Keep the line
            </button>
            <button type="button" className="bad" disabled={!ready} aria-disabled={busy !== "" || undefined} onClick={() => void removeLine(dropping)}>
              {busy === "Removing" ? "Removing" : "Yes, remove it"}
            </button>
          </div>
        </div>
      ) : undefined}
      {asking ? (
        // and for each step: in a box kept from the last question `autoFocus` does not run
        <div
          key={asking}
          className="inv-ask"
          role="alertdialog"
          aria-label={`${STEPS[asking].name} the order from ${label}`}
          aria-describedby={`ask-${order.id}`}
          onKeyDown={(e) => (e.key === "Escape" ? putAway() : undefined)}
        >
          {/* COPY-OK: the consequence, said before the press that cannot be undone */}
          <p id={`ask-${order.id}`}>
            {question(asking, label, units)}
            {asking === "ordered" && broken ? ` ${broken}` : ""}
          </p>
          <div className="inv-actions">
            <button type="button" autoFocus data-again-safe aria-disabled={busy !== "" || undefined} onClick={putAway}>
              {STEPS[asking].no}
            </button>
            <button type="button" className={asking === "cancelled" ? "bad" : undefined} disabled={!ready} aria-disabled={busy !== "" || undefined} onClick={() => void confirm(asking)}>
              {busy || STEPS[asking].yes}
            </button>
          </div>
        </div>
      ) : undefined}
      {mayExport ? (
        <div className="inv-actions">
          {EXPORTS.map(([format, name]) => (
            <button key={format} type="button" disabled={!ready} aria-label={`Order from ${file}: ${name}`} onClick={() => exportIt(format)}>
              {name}
            </button>
          ))}
        </div>
      ) : undefined}
      {writer && order.canReceive ? (
        <div className="inv-actions">
          <label className="inv-check">
            Expected date
            <input ref={dateBox} type="date" aria-label={`Expected date for ${file}`} value={expected} onChange={(e) => setExpected(e.target.value)} onKeyDown={onEnter(() => void saveDate())} {...marks("date")} />
          </label>
          <button type="button" disabled={!ready} aria-disabled={busy !== "" || undefined} aria-label={which ? `Save date, order from ${file}` : undefined} onClick={() => void saveDate()}>
            {busy === "Saving date" ? "Saving date" : "Save date"}
          </button>
        </div>
      ) : undefined}
    </div>
  );
}
