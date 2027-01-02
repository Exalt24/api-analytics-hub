"use client";

import { type FormEvent, Fragment, useState } from "react";
import { amountText, api, ApiError, formatMoney, minorUnits, type DisputeItem, type LeftDispute, type OtherDispute } from "@/lib/api";
import { announce } from "@/lib/announce";
import { useChangedElsewhere } from "@/lib/changed";
import { focusOn } from "@/lib/focus";
import { moment, shortDay, UNFINISHED_DATE } from "@/lib/messages";
import { Said, useChange, useLoaded, type Change } from "./shared";
import { editDraft } from "@/lib/drafts";

const BUCKET: Record<string, string> = { OVERDUE: "Overdue", DUE_SOON: "Due soon", ON_TRACK: "On track", NO_DEADLINE: "No deadline", BAD_DEADLINE: "Deadline unreadable" };
const STATUS: Record<string, string> = { UNDER_REVIEW: "Under review", WON: "Won", LOST: "Lost", ACCEPTED: "Accepted", PREVENTED: "Prevented", CHARGE_REFUNDED: "Refunded" };
const TYPED = [
  ["ordered_at", "Order date", "date"],
  ["delivered_at", "Delivery date", "date"],
  ["avs_result", "Address check result", "text"],
  ["cvv_result", "Security code result", "text"],
  ["customer_ip", "Customer IP address", "text"],
  ["policy_url", "Policy link", "url"],
  ["refunded_total", "Refunded", "money"],
  ["customer_messages", "Number of messages with the customer", "count"],
] as const;
const HELD_AS: Record<string, string> = { tracking_numbers: "Tracking numbers", delivery_reported: "Delivery reported by the carrier", ...Object.fromEntries(TYPED.map(([key, label]) => [key, label])) };
/** For an item a fact was typed about: what was noted, and the thing that is still to be attached. */
const NOTED: Record<string, readonly [string, string]> = {
  order_confirmation: ["the order date", "the order confirmation"],
  delivery_proof: ["a delivery date", "the carrier's proof of delivery"],
  refund_record: ["the amount refunded", "the refund record"],
  customer_messages: ["the number of messages", "the messages themselves"],
};

const orderName = (d: { order_name: string | null; order_id: string }) => d.order_name ?? (d.order_id || "unknown");

/** A held value as it is read and copied. */
function shown(key: string, value: unknown, currency: string): string {
  if (key === "refunded_total") return formatMoney(Number(value), currency);
  // a time the carrier or the store sent; a plain date is left as typed, since reading it as a time could move the day
  if (typeof value === "string" && /^\d{4}-\d{2}-\d{2}T/.test(value)) return moment(value);
  return Array.isArray(value) ? value.join(", ") : String(value);
}

/** What a box holds for a fact already typed. A value the box cannot take (an old free text date) is left out of it and still shown above. */
function inBox(kind: string, value: string | number | undefined, currency: string): string {
  if (value === undefined) return "";
  if (kind === "money") return amountText(Number(value), currency);
  if (kind === "date") return /^\d{4}-\d{2}-\d{2}/.test(String(value)) ? String(value).slice(0, 10) : "";
  return String(value);
}

function Held({ item, name }: { item: DisputeItem; name: string }) {
  // copying changes nothing on the server, so it does not wait its turn behind a read of the disputes
  const change = useChange(async () => undefined);
  const held = Object.entries(item.facts);
  if (held.length === 0) return null;
  return (
    <>
    <ul className="small" aria-label={`Facts held for order ${name}`}>
      {held.map(([key, value]) => (
        <li key={key}>
          {HELD_AS[key] ?? key}: {shown(key, value, item.currency)}{" "}
          <button
            type="button"
            className="linkish"
            aria-label={`Copy ${HELD_AS[key] ?? key} for order ${name}`}
            onClick={() =>
              void change.run("Copying", async () => {
                try {
                  await navigator.clipboard.writeText(shown(key, value, item.currency));
                } catch {
                  // nothing left the page, which is not the same as a change whose answer never came
                  throw new ApiError(400, "Copy failed. Select the text and copy it.");
                }
                return `Copied: ${HELD_AS[key] ?? key}.`;
              })
            }
          >
            Copy
          </button>
        </li>
      ))}
    </ul>
    <Said change={change} />
    </>
  );
}

/** The order, numbered when another dispute waiting is on the same one, so their controls are told apart. */
function disputeName(item: DisputeItem, all: DisputeItem[]): string {
  const same = all.filter((other) => orderName(other) === orderName(item));
  return same.length < 2 ? orderName(item) : `${orderName(item)}, dispute ${same.indexOf(item) + 1} of ${same.length}`;
}

function Dispute({ item, name, evidence, change, canRun }: { item: DisputeItem; name: string; evidence: Record<string, string>; change: Change; canRun: boolean }) {
  const [bad, setBad] = useState(null as { key: string; text: string } | null);
  const note = `fact-${item.dispute_id.replace(/\W/g, "-")}`;

  function refuse(form: HTMLFormElement, key: string, text: string): string {
    setBad({ key, text });
    announce(text);
    focusOn(form.elements.namedItem(key) as HTMLInputElement);
    return "";
  }

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const filled = new FormData(form);
    void change.run("Saving", async () => {
      setBad(null);
      // only what differs from what is held is sent; an emptied box takes its fact away
      const facts: Record<string, string | number> = {};
      for (const [key, label, kind] of TYPED) {
        // a date typed in part, or one that does not exist, reads as empty, and an empty box takes the held date away
        if (kind === "date" && (form.elements.namedItem(key) as HTMLInputElement).validity.badInput) return refuse(form, key, `${label}: ${UNFINISHED_DATE}`);
        const value = String(filled.get(key) ?? "").trim();
        if (value === inBox(kind, item.typed[key], item.currency)) continue;
        if (!value) facts[key] = "";
        else if (kind === "money") {
          const minor = minorUnits(value, item.currency);
          if (minor === null) return refuse(form, key, `${label}: write an amount like ${amountText(1250, item.currency)}.`);
          facts[key] = minor;
        } else if (kind === "count") {
          if (!/^\d{1,6}$/.test(value)) return refuse(form, key, `${label}: write a whole number.`);
          facts[key] = Number(value);
        } else facts[key] = value;
      }
      if (Object.keys(facts).length === 0) throw new ApiError(422, "Nothing was changed.");
      try {
        await api.saveDisputeFacts(item.connection_id, item.dispute_id, facts, Object.fromEntries(Object.keys(facts).map((key) => [key, item.typed[key] ?? ""])));
      } catch (err) {
        // the server names the box at the start of its sentence
        const named = err instanceof ApiError && err.status === 422 ? TYPED.find(([, label]) => err.message.startsWith(`${label}:`)) : undefined;
        if (!named) throw err;
        return refuse(form, named[0], (err as ApiError).message);
      }
      return "Saved.";
    });
  }

  return (
    <li data-focus-home>
      <strong data-focus-target>
        {formatMoney(item.amount, item.currency)}, order {name}
      </strong>{" "}
      ({BUCKET[item.bucket] ?? item.bucket})
      {item.evidence_due_by ? <div className="small">Evidence due {moment(item.evidence_due_by)}</div> : null}
      <div className="muted small">
        {item.store}. {item.reason.replaceAll("_", " ").toLowerCase()}.{item.contact_customer_first ? " Ask the customer why before anything else." : ""}
      </div>
      {item.missing.length ? <div className="bad small">Still needed: {item.missing.map((k) => evidence[k] ?? k).join("; ")}.</div> : null}
      {item.noted?.map((k) =>
        NOTED[k] ? (
          <div key={k} className="small">
            Noted: {NOTED[k][0]}. Still attach {NOTED[k][1]} from the Shopify admin.
          </div>
        ) : null,
      )}
      {item.missing.includes("tracking") ? <div className="small">A tracking number is given under Shipments above: follow order {name} with it.</div> : null}
      {item.have.length ? <div className="muted small">Held: {item.have.map((k) => evidence[k] ?? k).join("; ")}.</div> : null}
      <Held item={item} name={name} />
      {canRun ? (
        <details className="ask">
          <summary aria-label={`Add or change facts for order ${name}`}>Add or change facts</summary>
          <form ref={editDraft(`facts-${name}`)} className="signing-form" aria-label={`Facts for order ${name}`} onSubmit={save} noValidate key={JSON.stringify(item.typed)}>
            {TYPED.map(([key, label, kind]) => (
              // the error is beside the label and not inside it, where it would be read as part of the box's name
              <Fragment key={key}>
              <label className="field">
                {kind === "money" ? `${label} (${item.currency})` : label}
                <input
                  name={key}
                  type={kind === "date" || kind === "url" ? kind : "text"}
                  inputMode={kind === "money" ? "decimal" : kind === "count" ? "numeric" : undefined}
                  autoComplete="off"
                  maxLength={500}
                  defaultValue={inBox(kind, item.typed[key], item.currency)}
                  aria-invalid={bad?.key === key || undefined}
                  aria-describedby={bad?.key === key ? `${note}-${key}` : undefined}
                />
              </label>
              {bad?.key === key ? (
                <span className="bad small" id={`${note}-${key}`}>
                  {bad.text}
                </span>
              ) : null}
              </Fragment>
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

function Others({ heading, disputes }: { heading: string; disputes: OtherDispute[] }) {
  if (disputes.length === 0) return null;
  return (
    <>
      <h3 className="sub-heading">{heading}</h3>
      <ul className="signing-list" aria-label={heading}>
        {disputes.map((d) => (
          <li key={`${d.connection_id} ${d.dispute_id}`}>
            <strong>
              {formatMoney(d.amount, d.currency)}, order {orderName(d)}
            </strong>{" "}
            ({STATUS[d.status] ?? d.status})<div className="muted small">{d.store}.{d.finalized_on ? ` Decided ${d.finalized_on.slice(0, 10)}.` : ""}</div>
          </li>
        ))}
      </ul>
    </>
  );
}

/** Open disputes of a store that was disconnected: nothing can be followed or typed here any more, and the date still runs. */
function Left({ disputes }: { disputes: LeftDispute[] }) {
  if (disputes.length === 0) return null;
  const heading = "Still due from a disconnected store";
  return (
    <>
      <h3 className="sub-heading">{heading}</h3>
      <p className="small">These are no longer followed here. Answer each in the Shopify admin before its date, or connect the store again.</p>
      <ul className="signing-list" aria-label={heading}>
        {disputes.map((d) => (
          <li key={`${d.connection_id} ${d.dispute_id}`}>
            <strong>
              {formatMoney(d.amount, d.currency)}, order {orderName(d)}
            </strong>
            <div className="bad small">
              {d.store}. Evidence due {shortDay(d.evidence_due_by)}.
            </div>
          </li>
        ))}
      </ul>
    </>
  );
}

export function DisputesSection({ canRun }: { canRun: boolean }) {
  const { data, error, reload } = useLoaded(api.disputes);
  useChangedElsewhere("shipments", reload);
  useChangedElsewhere("connected", reload);
  const change = useChange(reload);

  return (
    <section data-focus-home aria-labelledby="disputes-heading">
      <h2 id="disputes-heading" tabIndex={-1}>Payment disputes</h2>
      <p className="muted small">Read from each Shopify store. Evidence is sent from the Shopify admin; this page says what is due and what is missing.</p>
      <ul className="signing-list" aria-label="Stores">
        {data?.stores.map((s) => (
          <li key={s.connection_id}>
            {s.store}: {s.read_at ? `read ${moment(s.read_at)}, then every few hours` : "not read yet"} {s.problem ? <div className="bad small">{s.problem}</div> : null}
            {canRun ? (
              <button
                type="button"
                className="linkish"
                aria-label={`Read disputes of ${s.store}`}
                onClick={() =>
                  void change.run("Reading the store", async () => {
                    const done = await api.readDisputes(s.connection_id);
                    if (done.problem) {
                      await reload();
                      throw new ApiError(424, done.problem);
                    }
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
          Disputes: {data.stats.total}. Open amount, waiting for evidence or under review:{" "}
          {Object.entries(data.stats.at_stake)
            .map(([currency, amount]) => formatMoney(amount, currency))
            .join(", ") || "none"}
          .{data.stats.win_rate_pct === null ? "" : ` Won ${data.stats.win_rate_pct}% of those decided.`}
        </p>
      ) : null}
      {data && data.queue.length > 0 ? <h3 className="sub-heading">Waiting for evidence</h3> : null}
      <ul className="signing-list" aria-label="Disputes waiting for evidence">
        {data?.queue.map((item) => (
          <Dispute key={`${item.connection_id} ${item.dispute_id}`} item={item} name={disputeName(item, data.queue)} evidence={data.evidence} change={change} canRun={canRun} />
        ))}
      </ul>
      <Left disputes={data?.left ?? []} />
      <Others heading="Under review by the bank" disputes={(data?.others ?? []).filter((d) => d.status === "UNDER_REVIEW")} />
      <Others heading="Decided" disputes={(data?.others ?? []).filter((d) => d.status !== "UNDER_REVIEW")} />
      <Said change={change} loadError={error} />
    </section>
  );
}
