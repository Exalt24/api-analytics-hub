"use client";

import { type FormEvent } from "react";
import { api, ApiError, type ReceiptRow } from "@/lib/api";
import { Said, useChange, useLoaded } from "./shared";

const MAX_BYTES = 5 * 1024 * 1024;
const STATUS = { ok: "Adds up", needs_review: "Needs a look", confirmed: "Confirmed" };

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

export function ReceiptsSection({ canRun }: { canRun: boolean }) {
  const { data, error, reload } = useLoaded(api.receipts);
  const change = useChange(reload);

  function add(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const file = (form.elements.namedItem("file") as HTMLInputElement).files?.[0];
    void change.run("Reading the receipt", async () => {
      if (!file) throw new ApiError(422, "Choose a picture or PDF of a receipt.");
      if (file.size > MAX_BYTES) throw new ApiError(422, "That file is over 5 MB. Choose a smaller one.");
      const answer = await api.addReceipt(file.name, await base64Of(file));
      form.reset();
      if (answer.already_read) return `${file.name} was already read.`;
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
                return `New receipts read from the folder: ${answer.read}.`;
              })
            }
          >
            Read the Dropbox folder now
          </button>
        </>
      ) : null}
      {data && data.receipts.length === 0 ? <p className="empty">No receipt has been read yet.</p> : null}
      <ul className="signing-list" aria-label="Receipts read">
        {data?.receipts.map((r) => (
          <li key={r.id}>
            <strong>{r.name}</strong> ({STATUS[r.status]})<div className="muted small">{figures(r)}</div>
            {r.problems.map((p) => (
              <div className="bad small" key={p}>
                {p}
              </div>
            ))}
            {r.filed_path ? (
              <div className="muted small">
                Filed at {r.filed_path}
                {r.filed_link ? (
                  <>
                    {" "}
                    <a href={r.filed_link} rel="noreferrer" target="_blank">
                      Open the file
                    </a>
                  </>
                ) : null}
              </div>
            ) : null}
            {r.filing_problem ? <div className="bad small">Not filed: {r.filing_problem}</div> : null}
            {r.status === "needs_review" && canRun ? (
              <button
                type="button"
                className="linkish"
                aria-label={`Confirm ${r.name}`}
                onClick={() => void change.run("Confirming", async () => (await api.confirmReceipt(r.id), `${r.name} is confirmed.`))}
              >
                I checked it, confirm
              </button>
            ) : null}
          </li>
        ))}
      </ul>
      <Said change={change} loadError={error} />
    </section>
  );
}
