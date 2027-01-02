"use client";

import { type FormEvent } from "react";
import { api, ApiError, type NewShipment, type ShipmentRow } from "@/lib/api";
import { emptier } from "@/lib/boxes";
import { plural } from "@/lib/messages";
import { changed, useChangedElsewhere } from "@/lib/changed";
import { Finder, Said, useChange, useFound, type Change } from "./shared";
import { WideTable } from "@/components/WideTable";
import { draft, editDraft } from "@/lib/drafts";

const STATUS: Record<string, string> = {
  pending: "Not finished",
  tracking: "Tracking",
  needs_fix: "Number needs fixing",
  delivered: "Delivered",
  problem: "Delivery problem",
  stopped: "Tracking stopped",
  failed: "Gave up",
};
/** A run that ended in one of these did not do what was asked, so it is said as an error. */
const UNFINISHED = new Set(["pending", "failed", "needs_fix"]);

/** The largest whole number the database's carrier column holds. */
const CARRIER_MAX = 2_147_483_647;

/** The tracking number, email and carrier typed into a form, as the server takes them; an empty box is left out. */
function typed(form: HTMLFormElement, order_id: string): NewShipment {
  const filled = new FormData(form);
  const value = (name: string) => String(filled.get(name) ?? "").trim();
  const tracking_number = value("tracking_number");
  const email = value("email");
  const carrier = value("carrier");
  if (!order_id) throw new ApiError(422, tracking_number ? "Give the order number." : "Give the order number and the tracking number.");
  if (!tracking_number) throw new ApiError(422, "Give the tracking number.");
  if (carrier && (!/^[1-9]\d{0,9}$/.test(carrier) || Number(carrier) > CARRIER_MAX)) throw new ApiError(422, "A carrier code is a number, from the 17TRACK carrier list.", ["carrier"]);
  return { order_id, tracking_number, ...(email ? { email } : {}), ...(carrier ? { carrier: Number(carrier) } : {}) };
}

async function follow(body: NewShipment, reload: () => Promise<unknown>): Promise<string> {
  const answer = await api.addShipment(body);
  changed("shipments");
  const order = answer.order_id ?? body.order_id;
  if (answer.status === "unchanged") return `Order ${order} is already followed with that number.`;
  if (UNFINISHED.has(answer.status)) {
    await reload();
    throw new ApiError(424, `Order ${order} is saved. ${answer.note ?? "It is not being followed yet."}`);
  }
  return `Order ${order}: ${(STATUS[answer.status] ?? answer.status).toLowerCase()}. ${answer.note ?? ""}`.trim();
}

function told(s: ShipmentRow): string {
  if (s.customer_told) return "Yes";
  return s.told_number && s.told_number !== s.tracking_number ? `No, they still have ${s.told_number}` : "No";
}

function Row({ shipment: s, canRun, change, reload }: { shipment: ShipmentRow; canRun: boolean; change: Change; reload: () => Promise<unknown> }) {
  function edit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    // the number shown goes too, so a save from an old screen cannot undo a newer one
    void change.run("Saving the order", async () => {
      try {
        return await follow({ ...typed(form, s.order_id), was: s.tracking_number }, reload);
      } catch (err) {
        if (err instanceof ApiError && err.status === 409) await reload();
        throw err;
      }
    });
  }

  return (
    <tr data-focus-home role="row">
      <th scope="row" role="rowheader" data-focus-target data-label="Order">{s.order_id}</th>
      <td role="cell" data-label="Tracking number">{s.tracking_number}</td>
      <td role="cell" data-label="Status">{STATUS[s.status] ?? s.status}</td>
      <td role="cell" data-label="Customer told">{told(s)}</td>
      <td role="cell" data-label="Task">{s.task_id ? `${s.task_id}${s.task_status ? ` (${s.task_status})` : ""}` : "None"}</td>
      <td role="cell" data-label="Note">{s.note ?? ""}</td>
      {canRun ? (
        <td role="cell" data-label="Change">
          {s.status === "failed" ? (
            <button
              type="button"
              className="linkish"
              aria-label={`Try again: order ${s.order_id}`}
              onClick={() => void change.run("Trying the order again", () => follow({ order_id: s.order_id, tracking_number: s.tracking_number, was: s.tracking_number }, reload))}
            >
              Try again
            </button>
          ) : null}
          <details className="ask" open={s.needs !== null && s.needs !== undefined}>
            <summary aria-label={`Edit order ${s.order_id}`}>Edit</summary>
            <form key={s.tracking_number} ref={editDraft(`order-${s.order_id}`)} className="signing-form" aria-label={`Edit order ${s.order_id}`} onSubmit={edit} noValidate>
              <label className="field">
                Tracking number for order {s.order_id}
                <input name="tracking_number" autoComplete="off" maxLength={64} defaultValue={s.tracking_number} />
              </label>
              <label className="field">
                New customer email for order {s.order_id} (empty keeps it)
                <input name="email" type="email" autoComplete="off" maxLength={254} />
              </label>
              <label className="field">
                Carrier code for order {s.order_id} (only if asked)
                <input name="carrier" inputMode="numeric" autoComplete="off" maxLength={10} />
              </label>
              <button type="submit" className="primary">
                Save
              </button>
            </form>
          </details>
          <details className="ask">
            <summary aria-label={`Remove order ${s.order_id}`}>Remove</summary>
            <p>Order {s.order_id} is taken off this list and no longer followed, and the customer&apos;s email is erased from it. What the customer was already sent stays sent.</p>
            <button
              type="button"
              className="linkish"
              aria-label={`Yes, remove it: order ${s.order_id}`}
              onClick={() => void change.run("Removing the order", async () => (await api.removeShipment(s.order_id), changed("shipments"), `Order ${s.order_id} is removed.`))}
            >
              Yes, remove it
            </button>
          </details>
        </td>
      ) : null}
    </tr>
  );
}

export function ShipmentsSection({ canRun }: { canRun: boolean }) {
  const { data, error, reload, sought, look } = useFound(api.shipments, (answer, asked) =>
    answer.shipments.length === 0 && asked ? "No order or tracking number like that." : `${plural(answer.shipments.length, "order")} listed.`,
  );
  useChangedElsewhere("connected", reload);
  const change = useChange(reload);

  function add(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    void change.run("Following the order", async () => {
      const empty = emptier(form);
      const body = typed(form, String(new FormData(form).get("order_id") ?? "").trim());
      try {
        const said = await follow(body, reload);
        empty();
        return said;
      } catch (err) {
        // 424: the order is saved although it is not followed yet, so the boxes are done with
        if (err instanceof ApiError && err.status === 424) empty();
        throw err;
      }
    });
  }

  return (
    <section data-focus-home aria-labelledby="shipments-heading">
      <h2 id="shipments-heading" tabIndex={-1}>Shipments</h2>
      <p className="muted small">A Shopify fulfillment with a tracking number arrives here by itself once 17TRACK is connected. Any other order, or one shipped before then, can be typed in.</p>
      {canRun ? (
        <form ref={draft("shipment")} className="signing-form" aria-label="Follow an order" onSubmit={add} noValidate>
          <label className="field">
            Order number
            <input name="order_id" autoComplete="off" maxLength={64} />
          </label>
          <label className="field">
            Tracking number
            <input name="tracking_number" autoComplete="off" maxLength={64} />
          </label>
          <label className="field">
            Customer email (optional)
            <input name="email" type="email" autoComplete="off" maxLength={254} />
          </label>
          <label className="field">
            Carrier code (optional)
            <input name="carrier" inputMode="numeric" autoComplete="off" maxLength={10} />
          </label>
          <button type="submit" className="primary" aria-disabled={change.doing !== "" || undefined}>
            Follow order
          </button>
        </form>
      ) : null}
      {data ? <Finder label="Find an order" older={data.older} sought={sought} note="Older delivered orders are not listed; find one by its order or tracking number." look={look} /> : null}
      {data && data.shipments.length === 0 ? <p className="empty">{sought ? "No order or tracking number like that." : "No order is followed yet."}</p> : null}
      {data && data.shipments.length > 0 ? (
        <WideTable label="Followed orders, scrollable" wrap="table-wrap stack">
          <table aria-label="Followed orders">
            <thead>
              <tr>
                <th>Order</th>
                <th>Tracking number</th>
                <th>Status</th>
                <th>Customer told</th>
                <th>Task</th>
                <th>Note</th>
                {canRun ? <th>Change</th> : null}
              </tr>
            </thead>
            <tbody>
              {data.shipments.map((s) => (
                <Row key={s.order_id} shipment={s} canRun={canRun} change={change} reload={reload} />
              ))}
            </tbody>
          </table>
        </WideTable>
      ) : null}
      <Said change={change} loadError={error} />
    </section>
  );
}
