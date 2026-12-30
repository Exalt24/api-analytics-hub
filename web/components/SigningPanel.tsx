"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { KeyGate } from "@/components/KeyGate";
import { Waiting } from "@/components/Waiting";
import { isViewer, mayWrite, useAccount, type Account } from "@/lib/account";
import { announce } from "@/lib/announce";
import { ApiError, api, errorText, unanswered, type SigningRow } from "@/lib/api";
import { signingDates } from "@/lib/esign";
import { saveBlob, saveText } from "@/lib/report/download";

/** The backend's bounds (app/esign/service.py), met here before a large file is read and sent. */
const MAX_DOCUMENT_BYTES = 5 * 1024 * 1024;
const NAME_MAX = 200;
const EMAIL_MAX = 254;
const DAYS_MAX = 365;

const STATUS = { pending: "Waiting", signed: "Signed", declined: "Declined", expired: "Expired", withdrawn: "Withdrawn" };
const UNREACHED = "Could not reach the server. Check your connection, then try again.";

type Field = "file" | "name" | "email" | "days";
type Problem = { field: Field; text: string };

async function checkKey(): Promise<Account> {
  try {
    const me = await api.me();
    return { state: "ok", role: me.role, name: me.account, slug: me.slug };
  } catch (err) {
    return err instanceof ApiError && (err.status === 401 || err.status === 403) ? { state: "refused" } : { state: "unchecked" };
  }
}

async function base64Of(file: File): Promise<string> {
  const bytes = new Uint8Array(await file.arrayBuffer());
  let text = "";
  for (let i = 0; i < bytes.length; i += 0x8000) text += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(text);
}

/** The link as text a person can select, with a button that copies it. */
function ClientLink({ link, who }: { link: string; who: string }) {
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(link);
      announce("Link copied.");
    } catch {
      announce("Copy failed. Select the link and copy it.");
    }
  };
  return (
    <span className="client-link">
      <code>{link}</code>{" "}
      <button type="button" className="linkish" aria-label={`Copy link for ${who}`} onClick={() => void copy()}>
        Copy link
      </button>
    </span>
  );
}

export function SigningPanel() {
  const [apiKey, setApiKey] = useState(null as string | null);
  const [rows, setRows] = useState(null as SigningRow[] | null);
  const [error, setError] = useState(null as string | null);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState(null as Problem | null);
  const [made, setMade] = useState(null as SigningRow | null);
  const account = useAccount(apiKey, checkKey, rows);
  // the newest request: an answer to an older one, or to a key since signed out, is dropped
  const latest = useRef(0);
  const form = useRef(null as HTMLFormElement | null);

  const load = useCallback(async () => {
    const mine = ++latest.current;
    setError(null);
    if (!window.localStorage.getItem("apiKey")) {
      setRows(null);
      setLoading(false);
      return;
    }
    setLoading(true);
    try {
      const answer = await api.signing();
      if (mine === latest.current) setRows(answer.requests);
    } catch (err) {
      if (mine !== latest.current) return;
      setRows(null);
      setError(errorText(err, UNREACHED));
    } finally {
      if (mine === latest.current) setLoading(false);
    }
  }, []);

  const keyChanged = useCallback(
    (key: string | null) => {
      setApiKey(key);
      setRows(null);
      setMade(null);
      setProblem(null);
      void load();
    },
    [load],
  );

  useEffect(() => {
    keyChanged(window.localStorage.getItem("apiKey"));
  }, [keyChanged]);

  /** Put the person back in the box that is wrong; its sentence is read with it. */
  function refuse(next: Problem) {
    setProblem(next);
    (form.current?.elements.namedItem(next.field) as HTMLInputElement | undefined)?.focus();
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    const target = form.current;
    if (busy || !target) return;
    const data = new FormData(target);
    const file = (target.elements.namedItem("file") as HTMLInputElement).files?.[0];
    const name = String(data.get("name") ?? "").trim();
    const email = String(data.get("email") ?? "").trim();
    const days = Number(data.get("days"));
    if (!file) return refuse({ field: "file", text: "Choose the document to sign." });
    if (file.size === 0) return refuse({ field: "file", text: "That file is empty." });
    if (file.size > MAX_DOCUMENT_BYTES) return refuse({ field: "file", text: "That file is over 5 MB. Choose a smaller one." });
    if (!name) return refuse({ field: "name", text: "Type the signer's name." });
    if (!/^[^@\s]+@[^@\s]+$/.test(email)) return refuse({ field: "email", text: "Type the signer's email address." });
    if (!Number.isInteger(days) || days < 1 || days > DAYS_MAX) return refuse({ field: "days", text: `Enter 1 to ${DAYS_MAX} days.` });

    setProblem(null);
    setError(null);
    setMade(null);
    setBusy(true);
    try {
      const row = await api.createSigning({ document_b64: await base64Of(file), document_name: file.name.slice(-NAME_MAX), signer_name: name, signer_email: email, expires_in_hours: days * 24 });
      setMade(row);
      target.reset();
      announce(`Request made for ${row.signer_name}. Send them the link.`);
      await load();
    } catch (err) {
      if (unanswered(err)) {
        // the request may exist: the list is read again before anyone presses a second time
        const answer = await api.signing().catch(() => null);
        if (answer) setRows(answer.requests);
        setError("No answer came back, so the request may have been made. Check Requests below before creating it again.");
      } else setError(errorText(err, UNREACHED));
    } finally {
      setBusy(false);
    }
  }

  async function document_(row: SigningRow) {
    setError(null);
    try {
      saveBlob(await api.signingDocument(row.id), row.document_name);
      announce(`Saved ${row.document_name}`);
    } catch (err) {
      setError(errorText(err, UNREACHED));
    }
  }

  async function withdraw(row: SigningRow) {
    if (busy) return;
    setError(null);
    setBusy(true);
    try {
      await api.withdrawSigning(row.id);
      announce(`The request for ${row.signer_name} is withdrawn.`);
      setMade(null);
      await load();
    } catch (err) {
      setError(errorText(err, UNREACHED));
      // the signer may have answered in the meantime: the list is read again, and the reason stays on screen
      const answer = await api.signing().catch(() => null);
      if (answer) setRows(answer.requests);
    } finally {
      setBusy(false);
    }
  }

  async function certificate(row: SigningRow) {
    setError(null);
    try {
      const name = `certificate-${row.id}.txt`;
      saveText(await api.certificate(row.id), name, "text/plain;charset=utf-8");
      announce(`Saved ${name}`);
    } catch (err) {
      setError(errorText(err, UNREACHED));
    }
  }

  const marked = (field: Field) => (problem?.field === field ? { "aria-invalid": true, "aria-describedby": "signing-problem" } : {});

  return (
    <>
      <KeyGate
        onSet={keyChanged}
        next="Send a document, then copy the signer's link."
        account={account}
        readOnly="A viewer key can read requests. Sending needs an operator or admin key."
      />

      {error ? (
        <div className="error">
          <span role="alert">{error}</span>
          <button type="button" className="linkish" onClick={() => void load()}>
            Try again
          </button>
        </div>
      ) : null}

      {apiKey && mayWrite(account) && !isViewer(account) ? (
        <section data-focus-home aria-labelledby="send-heading">
          <h2 id="send-heading">Send a document</h2>
          <form ref={form} className="signing-form" onSubmit={(e) => void submit(e)} noValidate>
            <label className="field">
              Document, up to 5 MB
              <input type="file" name="file" {...marked("file")} />
            </label>
            <label className="field">
              Signer&apos;s name
              <input type="text" name="name" autoComplete="off" maxLength={NAME_MAX} readOnly={busy} {...marked("name")} />
            </label>
            <label className="field">
              Signer&apos;s email
              <input type="email" name="email" autoComplete="off" maxLength={EMAIL_MAX} readOnly={busy} {...marked("email")} />
            </label>
            <label className="field">
              Days to sign
              <input type="number" name="days" min={1} max={DAYS_MAX} defaultValue={3} readOnly={busy} {...marked("days")} />
            </label>
            <button type="submit" className="primary" aria-disabled={busy || undefined}>
              Create signing request
            </button>
          </form>
          {problem ? (
            <p id="signing-problem" className="bad small" role="alert">
              {problem.text}
            </p>
          ) : null}
          <p className="muted small">The hub sends no email. Copy the link and send it to the signer.</p>
          {busy ? <Waiting what="Making the request" /> : null}
          {made ? (
            <div className="ok-note">
              <span>Request made for {made.signer_name}.</span>
              {made.client_link ? (
                <>
                  <span>Send them this link. They also need a viewer key.</span>
                  <ClientLink link={made.client_link} who={made.signer_name} />
                </>
              ) : (
                <span>No link yet: client portals are not set up on this server.</span>
              )}
            </div>
          ) : null}
        </section>
      ) : null}

      {apiKey ? (
        <section data-focus-home aria-labelledby="requests-heading">
          <h2 id="requests-heading">Requests</h2>
          {loading && !rows ? <Waiting what="Loading the requests" /> : null}
          {rows && rows.length === 0 ? <p className="empty">No request has been made yet.</p> : null}
          {rows && rows.length > 0 ? (
            <ul className="signing-list">
              {rows.map((row) => (
                <li key={row.id}>
                  <strong>{row.document_name}</strong> ({STATUS[row.status]})
                  <div className="muted small">
                    {row.signer_name}, {row.signer_email}. {signingDates(row)}
                  </div>
                  {row.status === "pending" && row.client_link ? <ClientLink link={row.client_link} who={row.signer_name} /> : null}
                  <button type="button" className="linkish" aria-label={`Download document ${row.document_name}, sent to ${row.signer_name}`} onClick={() => void document_(row)}>
                    Download document
                  </button>{" "}
                  {row.status === "signed" ? (
                    <button type="button" className="linkish" aria-label={`Download certificate for ${row.document_name}`} onClick={() => void certificate(row)}>
                      Download certificate
                    </button>
                  ) : null}
                  {row.status === "pending" && mayWrite(account) && !isViewer(account) ? (
                    <details className="ask">
                      <summary aria-label={`Withdraw request for ${row.document_name}`}>Withdraw request</summary>
                      <p>{row.signer_name} can then no longer sign it. This cannot be undone.</p>
                      <button type="button" className="linkish" aria-disabled={busy || undefined} onClick={() => void withdraw(row)}>
                        Yes, withdraw it
                      </button>
                    </details>
                  ) : null}
                </li>
              ))}
            </ul>
          ) : null}
        </section>
      ) : null}
    </>
  );
}
