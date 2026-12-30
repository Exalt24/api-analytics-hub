"use client";

import { type FormEvent } from "react";
import { api, ApiError, formatMoney, type DisputeItem } from "@/lib/api";
import { Said, useChange, useLoaded, type Change } from "./shared";

const BUCKET: Record<string, string> = { OVERDUE: "Overdue", DUE_SOON: "Due soon", ON_TRACK: "On track", NO_DEADLINE: "No deadline", BAD_DEADLINE: "Deadline unreadable" };
const TYPED = [
  ["ordered_at", "Order date"],
  ["delivered_at", "Delivery date"],
  ["avs_result", "Address check result"],
  ["cvv_result", "Security code result"],
  ["customer_ip", "Customer IP address"],
  ["policy_url", "Policy link"],
  ["refunded_total", "Refunded, in cents"],
  ["customer_messages", "Messages with the customer"],
] as const;
const NUMBERS = new Set(["refunded_total", "customer_messages"]);

function Dispute({ item, evidence, change, canRun }: { item: DisputeItem; evidence: Record<string, string>; change: Change; canRun: boolean }) {
  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const filled = new FormData(form);
    const facts: Record<string, string | number> = {};
    for (const [key] of TYPED) {
      const value = String(filled.get(key) ?? "").trim();
      if (value) facts[key] = NUMBERS.has(key) ? Number(value) : value;
    }
    void change.run("Saving", async () => {
      if (Object.keys(facts).length === 0) throw new ApiError(422, "Type at least one fact.");
      await api.saveDisputeFacts(item.connection_id, item.dispute_id, facts);
      form.reset();
      return "Saved.";
    });
  }

  return (
    <li>
      <strong>
        {formatMoney(item.amount, item.currency)}, order {item.order_id || "unknown"}
      </strong>{" "}
      ({BUCKET[item.bucket] ?? item.bucket}
      {item.hours_left === null ? "" : `, ${item.hours_left} h left`})
      <div className="muted small">
        {item.store}. {item.reason.replaceAll("_", " ").toLowerCase()}.{item.contact_customer_first ? " Ask the customer why before anything else." : ""}
      </div>
      {item.ready ? <div className="small">The evidence list is complete.</div> : null}
      {item.missing.length ? <div className="bad small">Still needed: {item.missing.map((k) => evidence[k] ?? k).join("; ")}.</div> : null}
      {item.have.length ? <div className="muted small">Held: {item.have.map((k) => evidence[k] ?? k).join("; ")}.</div> : null}
      {canRun ? (
        <details className="ask">
          <summary aria-label={`Add facts for order ${item.order_id}`}>Add facts</summary>
          <form className="signing-form" aria-label={`Facts for order ${item.order_id}`} onSubmit={save} noValidate>
            {TYPED.map(([key, label]) => (
              <label className="field" key={key}>
                {label}
                <input name={key} inputMode={NUMBERS.has(key) ? "numeric" : "text"} autoComplete="off" maxLength={500} />
              </label>
            ))}
            <button type="submit" className="primary">
              Save facts
            </button>
          </form>
        </details>
      ) : null}
    </li>
  );
}

export function DisputesSection({ canRun }: { canRun: boolean }) {
  const { data, error, reload } = useLoaded(api.disputes);
  const change = useChange(reload);

  return (
    <section data-focus-home aria-labelledby="disputes-heading">
      <h2 id="disputes-heading">Payment disputes</h2>
      <p className="muted small">Read from each Shopify store. Evidence is sent from the Shopify admin; this page says what is due and what is missing.</p>
      <ul className="signing-list" aria-label="Stores">
        {data?.stores.map((s) => (
          <li key={s.connection_id}>
            {s.store}: {s.read_at ? `read ${s.read_at.slice(0, 16).replace("T", " ")}, then every few hours` : "not read yet"}{" "}
            {s.problem ? <div className="bad small">{s.problem}</div> : null}
            {canRun ? (
              <button
                type="button"
                className="linkish"
                aria-label={`Read disputes of ${s.store}`}
                onClick={() =>
                  void change.run("Reading the store", async () => {
                    const done = await api.readDisputes(s.connection_id);
                    if (done.problem) throw new ApiError(424, `The store did not answer: ${done.problem}.`);
                    return `Disputes read: ${done.read}.`;
                  })
                }
              >
                Read disputes
              </button>
            ) : null}
          </li>
        ))}
      </ul>
      {data && data.stores.length === 0 ? <p className="empty">No Shopify store is connected.</p> : null}
      {data && data.stats.total > 0 ? (
        <p className="small">
          Disputes: {data.stats.total}. Open amount:{" "}
          {Object.entries(data.stats.at_stake)
            .map(([currency, amount]) => formatMoney(amount, currency))
            .join(", ") || "none"}
          .{data.stats.win_rate_pct === null ? "" : ` Won ${data.stats.win_rate_pct}% of those decided.`}
        </p>
      ) : null}
      <ul className="signing-list" aria-label="Disputes waiting for evidence">
        {data?.queue.map((item) => (
          <Dispute key={`${item.connection_id} ${item.dispute_id}`} item={item} evidence={data.evidence} change={change} canRun={canRun} />
        ))}
      </ul>
      <Said change={change} loadError={error} />
    </section>
  );
}
