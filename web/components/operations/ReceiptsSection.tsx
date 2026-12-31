"use client";

import { type FormEvent } from "react";
import { amountText, api, ApiError, minorUnits, type ReceiptRow } from "@/lib/api";
import { emptier } from "@/lib/boxes";
import { changed } from "@/lib/changed";
import { csvCell } from "@/lib/report/csv";
import { saveText } from "@/lib/report/download";
import { plural } from "@/lib/messages";
import { Finder, Said, useChange, useFound, type Change } from "./shared";

const MAX_BYTES = 5 * 1024 * 1024;
const STATUS = { ok: "Adds up", needs_review: "Needs a look", confirmed: "Confirmed" };
const FIGURES = [
  ["SUBTOTAL", "Subtotal"],
  ["DISCOUNT", "Discount"],
  ["TAX", "Tax"],
  ["TOTAL", "Total"],
] as const;

async function base64Of(file: File): Promise<string> {
  const bytes = new Uint8Array(await file.arrayBuffer());
  let text = "";
  for (let i = 0; i < bytes.length; i += 0x8000) text += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(text);
}

const figures = (r: ReceiptRow) =>
  Object.entries(r.fields)
    .map(([kind, f]) => `${kind.toLowerCase()} ${f.amount}`)
    .join(", ");

const COLUMNS = ["date", "paid_to", "currency", "subtotal", "discount", "tax", "total", "status", "file_name", "filed_at"];

/** The receipts as a file for the books: a row each, then the totals of each currency. */
export function receiptsCsv(receipts: readonly ReceiptRow[]): string {
  const sums = new Map<string, number[]>();
  const lines = receipts.map((r) => {
    const currency = r.currency ?? "";
    const sum = sums.get(currency) ?? [0, 0, 0, 0];
    const amounts = FIGURES.map(([kind], i) => {
      const amount = r.fields[kind]?.amount ?? "";
      const minor = minorUnits(amount.replace(/^-/, ""), currency || null);
      if (minor !== null) sum[i] += amount.startsWith("-") ? -minor : minor;
      return csvCell(amount, true);
    });
    sums.set(currency, sum);
    return [csvCell(r.receipt_date ?? ""), csvCell(r.vendor ?? ""), csvCell(currency), ...amounts, csvCell(r.readable ? STATUS[r.status] : "Could not be read"), csvCell(r.name), csvCell(r.filed_path ?? "")].join(",");
  });
  const totals = [...sums].map(([currency, sum]) => ["total", "", csvCell(currency), ...sum.map((minor) => amountText(minor, currency || null)), "", "", ""].join(","));
  return [COLUMNS.join(","), ...lines, ...totals].join("\r\n") + "\r\n";
}

/** Who it was paid to, when, and in which money; what was not found is left out. */
const paid = (r: ReceiptRow) => [r.vendor, r.receipt_date, r.currency].filter(Boolean).join(", ");

/** A file name, numbered when another receipt listed has the same one: a phone calls every picture image.jpg. */
function receiptName(r: ReceiptRow, all: ReceiptRow[]): string {
  const same = all.filter((other) => other.name === r.name);
  if (same.length < 2) return r.name;
  const told = [paid(r), r.fields.TOTAL?.amount].filter(Boolean).join(", ");
  return `${r.name} (${same.indexOf(r) + 1} of ${same.length}${told ? `, ${told}` : ""})`;
}

function Receipt({ r, name, canRun, change, reload }: { r: ReceiptRow; name: string; canRun: boolean; change: Change; reload: () => Promise<unknown> }) {
  function correct(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const filled = new FormData(event.currentTarget);
    const value = (name: string) => String(filled.get(name) ?? "").trim();
    // a figure left as it was is not sent, so it keeps the confidence it was read with
    const changed = FIGURES.filter(([kind]) => value(kind) !== (r.fields[kind]?.amount ?? ""));
    const details = (["vendor", "receipt_date", "currency"] as const).filter((key) => value(key) !== (r[key] ?? ""));
    void change.run("Saving the receipt", async () => {
      if (changed.length === 0 && details.length === 0) throw new ApiError(422, "Nothing was changed.");
      const saved = await api.editReceipt(r.id, {
        figures: Object.fromEntries(changed.map(([kind]) => [kind, value(kind)])),
        ...Object.fromEntries(details.map((key) => [key, value(key)])),
      });
      return `${name} is saved${saved.status === "ok" ? " and its figures add up" : ""}.`;
    });
  }

  function confirm() {
    const seen = Object.fromEntries(Object.entries(r.fields).map(([kind, f]) => [kind, f.amount]));
    void change.run("Confirming", async () => {
      try {
        await api.confirmReceipt(r.id, seen);
      } catch (err) {
        if (err instanceof ApiError && err.status === 409) await reload();
        throw err;
      }
      return `${name} is confirmed.`;
    });
  }

  return (
    <li data-focus-home>
      <strong data-focus-target>{name}</strong> ({r.readable ? STATUS[r.status] : "Could not be read"}){paid(r) ? <div className="small">{paid(r)}</div> : null}
      <div className="muted small">{figures(r)}</div>
      {r.problems.map((p) => (
        // a person who confirmed it has seen the warning: it stays as a note
        <div className={r.status === "confirmed" ? "muted small" : "bad small"} key={p}>
          {p}
        </div>
      ))}
      {r.filed_path ? (
        <div className="muted small">
          Filed at {r.filed_path}
          {r.filed_link ? (
            <>
              {" "}
              <a href={r.filed_link} rel="noreferrer" target="_blank" aria-label={`Open the file: ${name}`}>
                Open the file
              </a>
            </>
          ) : null}
        </div>
      ) : null}
      {r.filing_problem ? <div className="bad small">Not filed: {r.filing_problem}</div> : null}
      {canRun ? (
        <>
          {r.status === "needs_review" && r.readable ? (
            <button type="button" className="linkish" aria-label={`I checked it, confirm ${name}`} onClick={confirm}>
              I checked it, confirm
            </button>
          ) : null}
          <details className="ask">
            <summary aria-label={`Correct ${name}`}>Correct</summary>
            <form className="signing-form" aria-label={`Correct ${name}`} onSubmit={correct} noValidate key={JSON.stringify([r.fields, r.vendor, r.receipt_date, r.currency])}>
              <label className="field">
                Paid to
                <input name="vendor" autoComplete="off" maxLength={120} defaultValue={r.vendor ?? ""} />
              </label>
              <label className="field">
                Date on the receipt, like 2026-12-24
                <input name="receipt_date" autoComplete="off" maxLength={40} defaultValue={r.receipt_date ?? ""} />
              </label>
              <label className="field">
                Currency, like USD
                <input name="currency" autoComplete="off" maxLength={3} defaultValue={r.currency ?? ""} />
              </label>
              {FIGURES.map(([kind, label]) => (
                <label className="field" key={kind}>
                  {label}
                  <input name={kind} inputMode="decimal" autoComplete="off" maxLength={16} defaultValue={r.fields[kind]?.amount ?? ""} />
                </label>
              ))}
              <button type="submit" className="primary">
                Save the receipt
              </button>
            </form>
          </details>
          <details className="ask">
            <summary aria-label={`Remove ${name}`}>Remove</summary>
            <p>It is taken off this list. A copy already filed in Dropbox stays there.</p>
            <button type="button" className="linkish" aria-label={`Yes, remove it: ${name}`} onClick={() => void change.run("Removing", async () => (await api.removeReceipt(r.id), `${name} is removed.`))}>
              Yes, remove it
            </button>
          </details>
        </>
      ) : null}
    </li>
  );
}

export function ReceiptsSection({ canRun }: { canRun: boolean }) {
  const { data, error, reload, sought, look } = useFound(api.receipts, (answer, asked) =>
    answer.receipts.length === 0 && asked ? "No receipt like that." : `${plural(answer.receipts.length, "receipt")} listed.`,
  );
  const change = useChange(reload);
  const skipped = data?.skipped ?? [];

  function add(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const file = (form.elements.namedItem("file") as HTMLInputElement).files?.[0];
    void change.run("Reading the receipt", async () => {
      const empty = emptier(form);
      if (!file) throw new ApiError(422, "Choose a picture or PDF of a receipt.");
      if (file.size > MAX_BYTES) throw new ApiError(422, "That file is over 5 MB. Choose a smaller one.");
      const answer = await api.addReceipt(file.name, await base64Of(file));
      empty();
      if (answer.already_read) return `${file.name} was already read.`;
      if (answer.readable === false) {
        await reload();
        throw new ApiError(424, `${file.name} could not be read. Type its figures with Correct, or remove it.`);
      }
      return answer.status === "ok" ? `${file.name} is read and its figures add up.` : `${file.name} is read and needs a look.`;
    });
  }

  return (
    <section data-focus-home aria-labelledby="receipts-heading">
      <h2 id="receipts-heading">Receipts</h2>
      {canRun ? (
        <>
          <form className="signing-form" aria-label="Read a receipt" onSubmit={add} noValidate>
            <label className="field">
              Picture or PDF, up to 5 MB
              <input type="file" name="file" accept=".png,.jpg,.jpeg,.pdf,.tif,.tiff" />
            </label>
            <button type="submit" className="primary" aria-disabled={change.doing !== "" || undefined}>
              Read receipt
            </button>
          </form>
          <button
            type="button"
            className="linkish"
            onClick={() =>
              void change.run("Reading the Dropbox folder", async () => {
                const answer = await api.readInbox();
                // the connection says how the folder was found, so it is read again either way
                changed("tools");
                if (answer.problem) throw new ApiError(424, answer.problem);
                return `New receipts read from the folder: ${answer.read}.${answer.already_read ? ` Already read before: ${answer.already_read}.` : ""}${answer.skipped ? ` Files not taken: ${answer.skipped}, listed below.` : ""}`;
              })
            }
          >
            Read the Dropbox folder now
          </button>
        </>
      ) : null}
      {data ? <Finder label="Find a receipt" older={data.older} sought={sought} note="Older receipts are not listed; find one by its file name or who was paid." look={look} /> : null}
      {data && data.receipts.length > 0 ? (
        <button
          type="button"
          className="linkish"
          onClick={() =>
            void change.run("Writing the file", async () => {
              const { receipts } = await api.exportReceipts();
              saveText(receiptsCsv(receipts), "receipts.csv", "text/csv; charset=utf-8");
              return `${plural(receipts.length, "receipt")} written to receipts.csv.`;
            })
          }
        >
          Download the receipts as CSV
        </button>
      ) : null}
      {data && data.receipts.length === 0 ? <p className="empty">{sought ? "No receipt like that." : "No receipt has been read yet."}</p> : null}
      <ul className="signing-list" aria-label="Receipts read">
        {data?.receipts.map((r) => (
          <Receipt key={r.id} r={r} name={receiptName(r, data.receipts)} canRun={canRun} change={change} reload={reload} />
        ))}
      </ul>
      {skipped.length > 0 ? (
        <>
          <h3 className="sub-heading">Files in the folder that were not taken</h3>
          <ul className="signing-list" aria-label="Files not taken">
            {skipped.map((f) => (
              <li key={f.id}>
                <strong>{f.name}</strong>
                <div className="bad small">{f.reason}</div>
                {canRun ? (
                  <button type="button" className="linkish" aria-label={`Dismiss ${f.name}`} onClick={() => void change.run("Dismissing", async () => (await api.dismissSkipped(f.id), `${f.name} is dismissed.`))}>
                    Dismiss
                  </button>
                ) : null}
              </li>
            ))}
          </ul>
        </>
      ) : null}
      <Said change={change} loadError={error} />
    </section>
  );
}
