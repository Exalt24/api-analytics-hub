"use client";

import { type FormEvent } from "react";
import { api, ApiError, type ReceiptRow } from "@/lib/api";
import { emptier } from "@/lib/boxes";
import { isoDay } from "@/lib/receipt-date";
import { changed, useChangedElsewhere } from "@/lib/changed";
import { csvCell } from "@/lib/report/csv";
import { saveBlob, saveText } from "@/lib/report/download";
import { plural } from "@/lib/messages";
import { Finder, Said, useChange, useFound, type Change } from "./shared";
import { draft, editDraft } from "@/lib/drafts";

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

// in the order a receipt adds up, whatever order they were kept in
const inOrder = (kind: string) => FIGURES.findIndex(([known]) => known === kind);
const figures = (r: ReceiptRow) =>
  Object.entries(r.fields)
    .sort(([a], [b]) => inOrder(a) - inOrder(b))
    .map(([kind, f]) => `${kind.toLowerCase()} ${f.amount}`)
    .join(", ");

const COLUMNS = ["date", "date_as_printed", "paid_to", "currency", "subtotal", "discount", "tax", "total", "status", "file_name", "filed_at"];

/** How many decimals a currency is written with: none for yen, three for the dinars. */
function decimalsOf(currency: string): number {
  try {
    return new Intl.NumberFormat("en-US", { style: "currency", currency }).resolvedOptions().maximumFractionDigits ?? 2;
  } catch {
    return 2; // no currency, or a code this browser does not know
  }
}

/**
 * The receipts as a file for the books: a row each, then the totals of each currency. A receipt that still needs a look is not in a total: what it adds up
 * to is not settled, so it has a line of its own.
 */
export function receiptsCsv(receipts: readonly ReceiptRow[]): string {
  // sums are whole numbers of ten thousandths, so that nothing is lost whatever the currency's decimals
  type Sum = { at: number[]; decimals: number };
  const sums = new Map<string, Sum>(), unsettled = new Map<string, Sum>();
  const dated = receipts.map((r) => ({ r, day: isoDay(r.receipt_date, r.currency) }));
  dated.sort((a, b) => (a.day || "9999").localeCompare(b.day || "9999"));
  const lines = dated.map(({ r, day }) => {
    const currency = r.currency ?? "";
    const into = r.status === "needs_review" ? unsettled : sums;
    const sum = into.get(currency) ?? { at: [0, 0, 0, 0], decimals: decimalsOf(currency) };
    const amounts = FIGURES.map(([kind], i) => {
      const amount = r.fields[kind]?.amount ?? "";
      if (amount && Number.isFinite(Number(amount))) {
        sum.at[i] += Math.round(Number(amount) * 10_000);
        sum.decimals = Math.max(sum.decimals, amount.split(".")[1]?.length ?? 0);
      }
      return csvCell(amount, true);
    });
    // one with no figure at all adds nothing, and makes no line
    if (into === sums || FIGURES.some(([kind]) => r.fields[kind]?.amount)) into.set(currency, sum);
    return [day, csvCell(r.receipt_date ?? ""), csvCell(r.vendor ?? ""), csvCell(currency), ...amounts, csvCell(r.readable ? STATUS[r.status] : "Could not be read"), csvCell(r.name), csvCell(r.filed_path ?? "")].join(",");
  });
  const added = (label: string, said: string) => ([currency, sum]: [string, Sum]) =>
    [label, "", "", csvCell(currency), ...sum.at.map((units) => (units / 10_000).toFixed(sum.decimals)), said, "", ""].join(",");
  const totals = [...[...sums].map(added("total", "")), ...[...unsettled].map(added("not in total", STATUS.needs_review))];
  // the mark at the start tells a spreadsheet the file is UTF-8, so that accented names are not garbled
  return "\uFEFF" + [COLUMNS.join(","), ...lines, ...totals].join("\r\n") + "\r\n";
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

function Receipt({ r, name, canRun, files, change, reload }: { r: ReceiptRow; name: string; canRun: boolean; files: boolean; change: Change; reload: () => Promise<unknown> }) {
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
        // what the boxes were drawn from, so that a correction made elsewhere since is not overwritten
        seen: {
          ...Object.fromEntries(FIGURES.map(([kind]) => [kind, r.fields[kind]?.amount ?? ""])),
          vendor: r.vendor ?? "",
          receipt_date: r.receipt_date ?? "",
          currency: r.currency ?? "",
        },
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
      {r.has_file && files && !r.filed_link ? (
        <div>
          <button
            type="button"
            className="linkish"
            aria-label={`Download the file: ${name}`}
            onClick={() => void change.run("Getting the file", async () => (saveBlob(await api.receiptFile(r.id), r.name), `${name} is downloaded.`), true)}
          >
            Download the file
          </button>
        </div>
      ) : null}
      {r.filing_problem ? (
        <div className="bad small">
          {r.filed_path ? "" : "Not filed: "}
          {r.filing_problem}
        </div>
      ) : null}
      {canRun ? (
        <>
          {r.status === "needs_review" && r.readable ? (
            <button type="button" className="linkish" aria-label={`I checked it, confirm ${name}`} onClick={confirm}>
              I checked it, confirm
            </button>
          ) : null}
          <details className="ask">
            <summary aria-label={`Correct ${name}`}>Correct</summary>
            <form ref={editDraft(`receipt-${r.id}`)} className="signing-form" aria-label={`Correct ${name}`} onSubmit={correct} noValidate key={JSON.stringify([r.fields, r.vendor, r.receipt_date, r.currency])}>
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
                <input name="currency" autoComplete="off" maxLength={10} defaultValue={r.currency ?? ""} />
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
            <p>It is taken off this list and its file is no longer kept here. A copy already filed in Dropbox stays there.</p>
            <button type="button" className="linkish" aria-label={`Yes, remove it: ${name}`} onClick={() => void change.run("Removing", async () => (await api.removeReceipt(r.id), `${name} is removed.`))}>
              Yes, remove it
            </button>
          </details>
        </>
      ) : null}
    </li>
  );
}

export function ReceiptsSection({ canRun, files = true }: { canRun: boolean; files?: boolean }) {
  const { data, error, reload, sought, look } = useFound(api.receipts, (answer, asked) =>
    answer.receipts.length === 0 && asked ? "No receipt like that." : `${plural(answer.receipts.length, "receipt")} listed.`,
  );
  useChangedElsewhere("connected", reload);
  const change = useChange(reload);
  const skipped = data?.skipped ?? [];

  function add(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const file = (form.elements.namedItem("file") as HTMLInputElement).files?.[0];
    void change.run("Reading the receipt", async () => {
      const empty = emptier(form);
      // every refusal here is about the file, so the keyboard goes back to the box it is chosen in
      const refused = (why: string) => new ApiError(422, why, ["file"]);
      if (!file) throw refused("Choose a picture or PDF of a receipt.");
      if (file.size === 0) throw refused("That file is empty.");
      if (file.size > MAX_BYTES) throw refused("That file is over 5 MB. Choose a smaller one.");
      const answer = await api.addReceipt(file.name, await base64Of(file)).catch((err: unknown) => {
        throw err instanceof ApiError && err.status === 422 ? refused(err.message) : err;
      });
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
      <h2 id="receipts-heading" tabIndex={-1}>Receipts</h2>
      {canRun ? (
        <>
          <form ref={draft("receipt")} className="signing-form" aria-label="Read a receipt" onSubmit={add} noValidate>
            <label className="field">
              Picture or PDF, up to 5 MB
              <input type="file" name="file" accept=".png,.jpg,.jpeg,.pdf,.tif,.tiff" />
            </label>
            <button type="submit" className="primary" aria-disabled={change.doing !== "" || undefined}>
              Read receipt
            </button>
          </form>
          <p>
            <button
              type="button"
              className="linkish"
              onClick={() =>
                void change.run("Reading the Dropbox folder", async () => {
                  const answer = await api.readInbox();
                  // the connection says how the folder was found, so it is read again either way
                  changed("tools");
                  if (answer.problem) throw new ApiError(424, answer.problem);
                  return `New receipts read from the folder: ${answer.read}.${answer.unreadable ? ` Could not be read: ${answer.unreadable}. Type the figures in below, or remove the file.` : ""}${answer.already_read ? ` Already read before: ${answer.already_read}.` : ""}${answer.skipped ? ` Files not taken: ${answer.skipped}, listed below.` : ""}`;
                })
              }
            >
              Read the Dropbox folder now
            </button>
          </p>
        </>
      ) : null}
      {data ? <Finder label="Find a receipt" older={data.older} sought={sought} note="Older receipts are not listed; find one by its file name or who was paid." look={look} /> : null}
      {files && data && data.receipts.length > 0 ? (
        <p>
          <button
            type="button"
            className="linkish"
            onClick={() =>
              void change.run("Writing the file", async () => {
                const { receipts } = await api.exportReceipts();
                saveText(receiptsCsv(receipts), "receipts.csv", "text/csv; charset=utf-8");
                return `${plural(receipts.length, "receipt")} written to receipts.csv.`;
              }, true)
            }
          >
            Download the receipts as CSV
          </button>
        </p>
      ) : null}
      {data && data.receipts.length === 0 ? <p className="empty">{sought ? "No receipt like that." : "No receipt has been read yet."}</p> : null}
      <ul className="signing-list" aria-label="Receipts read">
        {data?.receipts.map((r) => (
          <Receipt key={r.id} r={r} name={receiptName(r, data.receipts)} canRun={canRun} files={files} change={change} reload={reload} />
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
