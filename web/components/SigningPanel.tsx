"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { MISSED } from "@/components/Answer";
import { KeyGate } from "@/components/KeyGate";
import { CopyButton } from "@/components/CopyButton";
import { Waiting } from "@/components/Waiting";
import { isViewer, mayDownload, mayWrite, useAccount, type Account } from "@/lib/account";
import { announce } from "@/lib/announce";
import { ApiError, api, errorText, unanswered, type SigningRow } from "@/lib/api";
import { emptier } from "@/lib/boxes";
import { newKey } from "@/lib/send-key";
import { namedDocument, signingDates } from "@/lib/esign";
import { moment } from "@/lib/messages";
import { useFailure } from "@/lib/failure";
import { focusOn, held, intoView } from "@/lib/focus";
import { saveBlob, saveText } from "@/lib/report/download";
import { draft, dropDraft, redraft } from "@/lib/drafts";
import { useLateWrites } from "@/lib/late";

/** The backend's bounds (app/esign/service.py), met here before a large file is read and sent. */
const MAX_DOCUMENT_BYTES = 5 * 1024 * 1024;
const NAME_MAX = 200;
/** The end of a long file name, never starting on half a character: the hub cannot save that. */
const endOf = (name: string): string => name.slice(-NAME_MAX).replace(/^\p{Surrogate}/u, "");
const EMAIL_MAX = 254;
const DAYS_MAX = 365;

const STATUS = { pending: "Waiting", signed: "Signed", declined: "Declined", expired: "Expired", withdrawn: "Withdrawn" };
const UNREACHED = "Could not reach the server. Check your connection, then try again.";

type Field = "file" | "name" | "email" | "days";
type Problem = { field: Field; text: string; time?: number };

async function checkKey(): Promise<Account> {
  try {
    const me = await api.me();
    return { state: "ok", role: me.role, name: me.account, slug: me.slug, downloads: me.downloads };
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
function ClientLink({ link, who, what }: { link: string; who: string; what: string }) {
  return (
    <span className="client-link">
      <code>{link}</code>{" "}
      <CopyButton text={link} label={`Copy link for ${who}, ${what}`} done="Link copied." failed="Copy failed. Select the link and copy it.">
        Copy link
      </CopyButton>
    </span>
  );
}

/** Said on the row that was pressed, and brought into view: the top of the page is off the screen of a phone by then. */
function RowNote({ note }: { note: { text: string; bad: boolean } }) {
  const show = useCallback((element: HTMLElement | null) => intoView(element), []);
  return note.bad ? (
    <div ref={show} className="error" role="alert" data-focus-target>
      {note.text}
    </div>
  ) : (
    <p ref={show} className="ok-note" data-focus-target>
      {note.text}
    </p>
  );
}

export function SigningPanel() {
  const [apiKey, setApiKey] = useState(null as string | null);
  const [rows, setRows] = useState(null as SigningRow[] | null);
  const [error, setError] = useFailure();
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [missed, setMissed] = useState(false);
  const [problem, setProblem] = useState(null as Problem | null);
  const [made, setMade] = useState(null as SigningRow | null);
  // why the form's last press did not work, said under the form
  const [unsent, setUnsent] = useState(null as string | null);
  // what became of the last press on a row, said on that row
  const [note, setNote] = useState(null as { id: string; text: string; bad: boolean } | null);
  const [withdrawing, setWithdrawing] = useState("");
  const [missedRow, setMissedRow] = useState("");
  const account = useAccount(apiKey, checkKey, rows);
  // the newest request: an answer to an older one, or to a key since signed out, is dropped
  const latest = useRef(0);
  const refusals = useRef(0);
  const form = useRef(null as HTMLFormElement | null);
  // the names of files chosen before the page was left: a file cannot be kept, so it is asked for again
  const [lost, setLost] = useState([] as string[]);
  const keptForm = useCallback((element: HTMLFormElement | null) => {
    form.current = element;
    return draft("signing", setLost)(element);
  }, []);
  // counts the changes of key: an answer asked for with an earlier one is dropped
  const session = useRef(0);
  // the downloads on their way, so that a second press asks for nothing and the row says it is waiting
  const asked = useRef(new Set<string>());
  // the key of the request still waiting for an answer, and the request it was made for
  const pending = useRef({ text: "", key: "" });
  const [getting, setGetting] = useState<readonly string[]>([]);

  /** `again` is a press of Try again: the sentence and its button stay until the answer, so the keyboard is not thrown to the top. */
  const load = useCallback(async (again?: boolean) => {
    const mine = ++latest.current;
    if (!again) setError(null);
    if (!window.localStorage.getItem("apiKey")) {
      setRows(null);
      setLoading(false);
      return;
    }
    setLoading(true);
    try {
      const answer = await api.signing();
      if (mine === latest.current) {
        setRows(answer.requests);
        setError(null);
      }
    } catch (err) {
      if (mine !== latest.current) return;
      setRows(null);
      setError(errorText(err, UNREACHED), again);
    } finally {
      if (mine === latest.current) setLoading(false);
    }
  }, [setError]);
  useLateWrites(load);

  const keyChanged = useCallback(
    (key: string | null) => {
      session.current += 1;
      asked.current.clear();
      setGetting([]);
      setBusy(false);
      setApiKey(key);
      setRows(null);
      setMade(null);
      setProblem(null);
      setUnsent(null);
      setNote(null);
      setWithdrawing("");
      void load();
    },
    [load],
  );

  useEffect(() => {
    keyChanged(window.localStorage.getItem("apiKey"));
  }, [keyChanged]);

  /** Put the person back in the box that is wrong; its sentence is read with it. */
  function refuse(next: Problem) {
    // numbered, so that the same sentence said again is a new line and is read out again
    setProblem({ ...next, time: ++refusals.current });
    focusOn(form.current?.elements.namedItem(next.field) as HTMLInputElement | undefined);
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    const target = form.current;
    if (!target) return;
    const data = new FormData(target);
    const file = (target.elements.namedItem("file") as HTMLInputElement).files?.[0];
    if (busy) {
      // the same press twice is one press; another document is answered, so that nobody takes it for sent
      const again = JSON.stringify([file?.name, file?.size, file?.lastModified, String(data.get("name") ?? "").trim(), String(data.get("email") ?? "").trim(), Number(data.get("days"))]);
      if (withdrawing || (pending.current.text && again !== pending.current.text)) {
        setMissed(true);
        announce(MISSED);
      }
      return;
    }
    setMissed(false);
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
    setUnsent(null);
    setMade(null);
    setBusy(true);
    setLost([]);
    dropDraft(target);
    const mine = session.current;
    // read before anything is sent: a file saved again since it was chosen cannot be read, and no request was made then
    let document_b64: string;
    try {
      document_b64 = await base64Of(file);
    } catch {
      setBusy(false);
      (target.elements.namedItem("file") as HTMLInputElement).value = "";
      redraft(target);
      return refuse({ field: "file", text: "That file changed or could not be read. Choose it again." });
    }
    if (mine !== session.current) return;
    const empty = emptier(target);
    try {
      const what = JSON.stringify([file.name, file.size, file.lastModified, name, email, days]);
      if (pending.current.text !== what) pending.current = { text: what, key: newKey() };
      const row = await api.createSigning({ document_b64, document_name: endOf(file.name), signer_name: name, signer_email: email, expires_in_hours: days * 24, key: pending.current.key });
      pending.current = { text: "", key: "" };
      if (mine !== session.current) return;
      setMade(row);
      empty();
      if (target.isConnected) redraft(target);
      announce(`Request made for ${row.signer_name}. ${row.client_link ? "Send them the link." : "No link yet: client portals are not set up on this server."}`);
      await load();
    } catch (err) {
      if (mine !== session.current) return;
      redraft(target);
      if (unanswered(err)) {
        // the request may exist: the list is read again before anyone presses a second time
        const answer = await api.signing().catch(() => null);
        if (answer) setRows(answer.requests);
        setUnsent("No answer came back, so the request may have been made. Pressing the button again with the same boxes will not make it twice.");
      } else setUnsent(errorText(err, UNREACHED));
    } finally {
      if (mine === session.current) setBusy(false);
    }
  }

  /** One download at a time for each thing on a row. A file that arrives after the key changed is not saved. */
  async function fetchOnce(tag: string, id: string, get: () => Promise<() => string>) {
    if (asked.current.has(tag)) return;
    asked.current.add(tag);
    setGetting([...asked.current]);
    setNote(null);
    const mine = session.current;
    try {
      const save = await get();
      if (mine === session.current) announce(`Saved ${save()}`);
    } catch (err) {
      if (mine === session.current) setNote({ id, text: errorText(err, UNREACHED), bad: true });
    } finally {
      if (mine === session.current) {
        asked.current.delete(tag);
        setGetting([...asked.current]);
      }
    }
  }

  const document_ = (row: SigningRow) =>
    fetchOnce(`document ${row.id}`, row.id, async () => {
      const file = await api.signingDocument(row.id);
      return () => (saveBlob(file, row.document_name), row.document_name);
    });

  async function withdraw(row: SigningRow) {
    if (busy) {
      // the same button twice is one press; another request's is answered beside it, so that it is not taken for withdrawn
      if (withdrawing !== row.id) {
        setMissedRow(row.id);
        announce(MISSED);
      }
      return;
    }
    setMissedRow("");
    setNote(null);
    setBusy(true);
    setWithdrawing(row.id);
    const mine = session.current;
    const said = `The request for ${row.signer_name} is withdrawn.`;
    try {
      await api.withdrawSigning(row.id);
      if (mine !== session.current) return;
      announce(said);
      setNote({ id: row.id, text: said, bad: false });
      setMade(null);
      await load();
    } catch (err) {
      if (mine !== session.current) return;
      // the signer may have answered in the meantime, or only the reply was lost: the list is read before anything is said
      const answer = await api.signing().catch(() => null);
      if (mine !== session.current) return;
      if (answer) setRows(answer.requests);
      if (answer?.requests.some((r) => r.id === row.id && r.status === "withdrawn")) {
        announce(said);
        setNote({ id: row.id, text: said, bad: false });
        setMade(null);
        return;
      }
      const lost = answer ? "No answer came back, and the request is still waiting. Try again." : "No answer came back, so the request may have been withdrawn. Reload the page to see.";
      setNote({ id: row.id, text: unanswered(err) ? lost : errorText(err, UNREACHED), bad: true });
    } finally {
      if (mine === session.current) {
        setBusy(false);
        setWithdrawing("");
      }
    }
  }

  const certificate = (row: SigningRow) =>
    fetchOnce(`certificate ${row.id}`, row.id, async () => {
      const { text, name } = await api.certificate(row.id);
      return () => (saveText(text, name, "text/plain;charset=utf-8"), name);
    });

  // the file the certificate itself says to keep, beside the document, to check it against later
  const certificateData = (row: SigningRow) =>
    fetchOnce(`data ${row.id}`, row.id, async () => {
      const { text, name } = await api.certificateData(row.id);
      return () => (saveText(text, name, "application/json;charset=utf-8"), name);
    });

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
          <button type="button" className="linkish" onClick={() => void load(true)}>
            Try again
          </button>
        </div>
      ) : null}

      {apiKey && mayWrite(account) && !isViewer(account) ? (
        <section data-focus-home aria-labelledby="send-heading">
          <h2 id="send-heading">Send a document</h2>
          <form ref={keptForm} className="signing-form" onSubmit={(e) => void held(() => submit(e))} noValidate>
            <label className="field">
              Document, up to 5 MB
              <input type="file" name="file" onChange={() => setLost([])} {...marked("file")} />
            </label>
            {lost.length > 0 ? <p className="muted small">Choose the document again: {lost[0]}. A file is not kept when you leave the page.</p> : null}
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
            <p key={problem.time} id="signing-problem" className="bad small" role="alert">
              {problem.text}
            </p>
          ) : null}
          <p className="muted small">The hub sends no email.{made && !made.client_link ? "" : " Copy the link and send it to the signer."}</p>
          {busy && !withdrawing ? <Waiting what="Making the request" /> : null}
        {missed ? <p className="bad small">{MISSED}</p> : null}
          {unsent ? (
            <div className="error" role="alert">
              {unsent}
            </div>
          ) : null}
          {made ? (
            <div className="ok-note">
              <span>Request made for {made.signer_name}.</span>
              {made.client_link ? (
                <>
                  <span>Send them this link. They also need a viewer key.</span>
                  <ClientLink link={made.client_link} who={made.signer_name} what={made.document_name} />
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
              {rows.map((row) => {
                // a file sent again is numbered, so that the old request can be told from the corrected one: the same number the client's page gives
                const what = namedDocument(row, rows);
                return (
                <li key={row.id}>
                  <strong>{what}</strong> ({STATUS[row.status]})
                  <div className="muted small">
                    {row.signer_name}, {row.signer_email}. {signingDates(row, moment)}
                    {row.status === "pending" && row.opened_at !== undefined ? (row.opened_at ? ` Opened ${moment(row.opened_at)}.` : " Not opened yet.") : ""}
                    {row.signed_with ? ` Signed with the key ${row.signed_with}.` : ""}
                  </div>
                  {row.status === "pending" && row.client_link ? <ClientLink link={row.client_link} who={row.signer_name} what={what} /> : null}
                  {mayDownload(account) ? (
                    <>
                      <button type="button" className="linkish" aria-label={`Download document ${what}, sent to ${row.signer_name}`} onClick={() => void document_(row)}>
                        Download document
                      </button>{" "}
                    </>
                  ) : null}
                  {row.status === "signed" && mayDownload(account) ? (
                    <>
                      <button type="button" className="linkish" aria-label={`Download certificate for ${what}, sent to ${row.signer_name}`} onClick={() => void certificate(row)}>
                        Download certificate
                      </button>{" "}
                      <button type="button" className="linkish" aria-label={`Download certificate data (JSON) for ${what}, sent to ${row.signer_name}`} onClick={() => void certificateData(row)}>
                        Download certificate data (JSON)
                      </button>
                    </>
                  ) : null}
                  {getting.includes(`document ${row.id}`) ? <Waiting what="Getting the document" /> : null}
                  {getting.includes(`certificate ${row.id}`) ? <Waiting what="Getting the certificate" /> : null}
                  {getting.includes(`data ${row.id}`) ? <Waiting what="Getting the certificate data" /> : null}
                  {row.status === "pending" && mayWrite(account) && !isViewer(account) ? (
                    <details className="ask">
                      <summary aria-label={`Withdraw request for ${what}, sent to ${row.signer_name}`}>Withdraw request</summary>
                      <p>{row.signer_name} can then no longer sign it. This cannot be undone.</p>
                      <button type="button" className="linkish" aria-label={`Yes, withdraw it: ${what}, sent to ${row.signer_name}`} aria-disabled={busy || undefined} onClick={() => void withdraw(row)}>
                        Yes, withdraw it
                      </button>
                    </details>
                  ) : null}
                  {withdrawing === row.id ? <Waiting what="Withdrawing the request" /> : null}
                  {note?.id === row.id ? <RowNote key={note.text} note={note} /> : null}
              {missedRow === row.id ? <p className="bad small">{MISSED}</p> : null}
                </li>
                );
              })}
            </ul>
          ) : null}
        </section>
      ) : null}
    </>
  );
}
