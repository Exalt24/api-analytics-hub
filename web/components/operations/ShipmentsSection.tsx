"use client";

import { type FormEvent } from "react";
import { api, ApiError } from "@/lib/api";
import { Said, useChange, useLoaded } from "./shared";

const STATUS: Record<string, string> = {
  pending: "Not finished",
  tracking: "Tracking",
  needs_fix: "Number needs fixing",
  delivered: "Delivered",
  problem: "Delivery problem",
  stopped: "Tracking stopped",
  failed: "Gave up",
};

export function ShipmentsSection({ canRun }: { canRun: boolean }) {
  const { data, error, reload } = useLoaded(api.shipments);
  const change = useChange(reload);

  function add(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const filled = new FormData(form);
    const order_id = String(filled.get("order_id") ?? "").trim();
    const tracking_number = String(filled.get("tracking_number") ?? "").trim();
    const email = String(filled.get("email") ?? "").trim();
    void change.run("Following the order", async () => {
      if (!order_id || !tracking_number) throw new ApiError(422, "Give the order number and the tracking number.");
      const answer = await api.addShipment({ order_id, tracking_number, ...(email ? { email } : {}) });
      form.reset();
      if (answer.status === "unchanged") return `Order ${order_id} is already followed with that number.`;
      return `Order ${order_id}: ${(STATUS[answer.status] ?? answer.status).toLowerCase()}. ${answer.note ?? ""}`.trim();
    });
  }

  return (
    <section data-focus-home aria-labelledby="shipments-heading">
      <h2 id="shipments-heading">Shipments</h2>
      <p className="muted small">A Shopify fulfillment with a tracking number arrives here by itself. Any other order can be typed in.</p>
      {canRun ? (
        <form className="signing-form" aria-label="Follow an order" onSubmit={add} noValidate>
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
          <button type="submit" className="primary" aria-disabled={change.doing !== "" || undefined}>
            Follow order
          </button>
        </form>
      ) : null}
      {data && data.shipments.length === 0 ? <p className="empty">No order is followed yet.</p> : null}
      {data && data.shipments.length > 0 ? (
        <div className="table-wrap">
          <table aria-label="Followed orders">
            <thead>
              <tr>
                <th>Order</th>
                <th>Tracking number</th>
                <th>Status</th>
                <th>Customer told</th>
                <th>Task</th>
                <th>Note</th>
              </tr>
            </thead>
            <tbody>
              {data.shipments.map((s) => (
                <tr key={s.order_id}>
                  <th scope="row">{s.order_id}</th>
                  <td>{s.tracking_number}</td>
                  <td>{STATUS[s.status] ?? s.status}</td>
                  <td>{s.customer_told ? "Yes" : "No"}</td>
                  <td>{s.task_id ? `${s.task_id}${s.task_status ? ` (${s.task_status})` : ""}` : "None"}</td>
                  <td>{s.note ?? ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      <Said change={change} loadError={error} />
    </section>
  );
}
