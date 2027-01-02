import type { Metadata } from "next";
import { cookies, headers } from "next/headers";
import { PORTAL_COOKIE, authorizePortal } from "@/lib/portal";
import {
  SIGN_DRAFT_COOKIE,
  SIGN_STATUS_TEXT,
  TYPED_NAME_MAX,
  fetchDocument,
  isRequestId,
  listSigningRequests,
  namedDocument,
  openSigningRequest,
  previewOf,
  readSignDraft,
  refusalMessage,
  senderName,
  signDoneText,
  signErrorField,
  signErrorText,
  type Preview,
} from "@/lib/esign";
import { DOWNLOADS_OFF } from "@/lib/key-limits";
import { LocalTime, SigningOutcome } from "@/components/LocalTime";
import { getDb } from "@/lib/server/db";
import { PdfPages } from "@/components/PdfPages";

export const metadata: Metadata = { title: "Sign a document" };
export const dynamic = "force-dynamic";

/** The document as it can be read here. A document that could not be fetched is said as that, and the page still loads. */
async function readPreview(key: string, id: string): Promise<Preview> {
  try {
    const fetched = await fetchDocument(key, id);
    if (fetched?.ok) return previewOf(new Uint8Array(await fetched.res.arrayBuffer()));
  } catch {
    /* the answer stopped part way */
  }
  return { kind: "unavailable" };
}

function Document({ id, name, preview, open }: { id: string; name: string; preview: Preview; open: boolean }) {
  if (preview.kind === "text")
    return (
      <>
        <pre className="document" tabIndex={0} role="region" aria-label={`The text of ${name}`}>
          {preview.text}
        </pre>
        {preview.cut ? <p className="muted small">Only the start is shown. Download the document to read all of it.</p> : null}
      </>
    );
  if (preview.kind === "pdf")
    return (
      <>
        <p>
          <a href={`/sign/${id}/document?view=1`} target="_blank" rel="noreferrer">
            Open the document in a new tab
          </a>
        </p>
        <PdfPages src={`/sign/${id}/document?view=1`} name={name} />
      </>
    );
  const why = preview.kind === "other" ? "This kind of file cannot be shown on the page." : "The document could not be shown just now.";
  return <p>{`${why} ${open ? "Download it and read it before you sign." : "Download it to read it."}`}</p>;
}

/**
 * One signing request in one client's portal. The key is checked against the host's tenant first; the request is then read from the backend with that key, which writes a
 * 'viewed' row to its audit log. The page shows the document's SHA-256 and the consent text the signature will carry, and takes the typed name and the tick. The form posts to
 * ./submit (a route handler that answers 303), see the note there.
 */
export default async function Page({
  params,
  searchParams,
}: {
  params: Promise<{ slug: string; id: string }>;
  searchParams: Promise<{ error?: string; done?: string }>;
}) {
  const { slug, id } = await params;
  const { error, done } = await searchParams;

  let access: Awaited<ReturnType<typeof authorizePortal>> | null = null;
  const jar = await cookies();
  const key = jar.get(PORTAL_COOKIE)?.value ?? "";
  let unchecked = false;
  try {
    access = key ? await authorizePortal(await getDb(), slug, key) : null;
    unchecked = access !== null && !access.ok && access.status === 503;
  } catch {
    unchecked = true;
  }
  if (!access || !access.ok) {
    return (
      <main>
        <h1>Client portal</h1>
        <p className="sub">{unchecked ? "The key could not be checked just now. Try again in a moment." : "Sign in with your viewer key on the portal home page first."}</p>
        <p>
          <a href={unchecked ? `/sign/${encodeURIComponent(id)}` : isRequestId(id) ? `/?next=${encodeURIComponent(`/sign/${id}`)}` : "/"}>{unchecked ? "Try again" : "Go to sign in"}</a>
        </p>
      </main>
    );
  }

  const h = await headers();
  const found = isRequestId(id)
    ? await openSigningRequest(key, id, { userAgent: h.get("user-agent"), forwardedFor: h.get("x-forwarded-for") })
    : null;
  if (!found || !found.ok) {
    // only a 404 means there is no such request: a service that is down or slow says nothing about it, so the way on is to try again
    const missing = !found || found.status === 404;
    return (
      <main>
        <h1>{access.tenant.name}</h1>
        <p className="error" role="alert">
          {found ? found.message : refusalMessage(404, undefined)}
        </p>
        {missing ? null : (
          <p>
            <a href={`/sign/${id}`}>Try again</a>
          </p>
        )}
        <p>
          <a href="/">Back to the portal</a>
        </p>
      </main>
    );
  }

  const req = found.value;
  const sender = senderName();
  // the same number the portal's list gives it; without the list the name stands alone
  const others = await listSigningRequests(key);
  const title = others.ok ? namedDocument({ id, document_name: req.document_name }, others.value) : req.document_name;
  // the backend gives this key no file, so neither the document nor a link to it is offered
  const noFiles = access.principal.downloads === false;
  const preview: Preview = noFiles ? { kind: "unavailable" } : await readPreview(key, id);
  const problem = signErrorText(error, req.status);
  const said = signDoneText(done, req.status);
  // shown with a refusal; one the service never took also comes back on a plain visit, which is what "Try again" and Back make
  const typed = readSignDraft(jar.get(SIGN_DRAFT_COOKIE)?.value);
  const draft = problem || typed?.unsent ? typed : undefined;
  // after a post the person is put where the answer is: the box to correct, or the sentence that says what happened
  const faulty = problem && req.status === "pending" ? signErrorField(error) : null;
  const marked = (field: "name" | "consent") => (faulty === field ? { autoFocus: true, "aria-invalid": true, "aria-describedby": "sign-problem" } : {});
  // the sentence that refuses a box is right above it: the page scrolls to the box, and what is under it can be left below the window
  const refusal = (field: "name" | "consent") =>
    faulty === field ? (
      <p id="sign-problem" className="bad small" role="alert">
        {problem}
      </p>
    ) : null;
  return (
    <main>
      <header className="top">
        <div>
          <h1>{title}</h1>
          <p className="sub">
            {req.status === "pending" ? `Sent by ${sender}, who asks you to sign it.` : `Sent by ${sender}.`} For {req.signer_name}. Status: {SIGN_STATUS_TEXT[req.status]}. {req.status === "pending" ? <>Expires <LocalTime iso={req.expires_at} />.</> : <SigningOutcome request={{ ...req, signed_at: req.signature?.signed_at }} />}
          </p>
        </div>
      </header>
      <p>
        <a href="/">Back to the portal</a>
      </p>
      {said ? (
        <p className="ok-note" tabIndex={-1} autoFocus>
          {said}
        </p>
      ) : null}
      {problem && faulty === null ? (
        <p id="sign-problem" className="error" role="alert" tabIndex={-1} autoFocus>
          {problem}
        </p>
      ) : null}
      <h2>The document</h2>
      {noFiles ? <p>{DOWNLOADS_OFF}</p> : <Document id={id} name={req.document_name} preview={preview} open={req.status === "pending"} />}
      <p>
        Document fingerprint (SHA-256): <code>{req.document_sha256}</code> ({req.document_bytes} bytes). {noFiles ? null : <a href={`/sign/${id}/document`}>Download the document</a>}
      </p>
      <h2>Consent</h2>
      <p>In the text below, &quot;the firm&quot; means {sender}.</p>
      <pre style={{ whiteSpace: "pre-wrap" }}>{req.consent_text}</pre>
      {req.status === "withdrawn" ? <p>The sender withdrew this request. There is nothing to sign.</p> : null}
      {req.signature ? (
        <p>
          Signed by {req.signature.signer_name_typed} at <LocalTime iso={req.signature.signed_at} />. Signature hash: <code>{req.signature.signature_hash}</code>
        </p>
      ) : null}
      {req.signature ? (
        <p>
          {noFiles ? "Downloads are off for this key, so there is no copy to take here. " : <>Keep your copy: <a href={`/sign/${id}/document`}>the signed document</a>, <a href={`/sign/${id}/certificate`}>the certificate</a> and{" "}
          <a href={`/sign/${id}/certificate?format=json`}>the certificate data (JSON)</a></>}
        </p>
      ) : null}
      {req.status === "pending" ? (
        <div className="keygate">
          <form method="post" action={`/sign/${id}/submit`}>
            <input type="hidden" name="consent_version" value={req.consent_version} />
            <input type="hidden" name="document_sha256" value={req.document_sha256} />
            {/* a signature says the signer could read the document first, so a key that cannot open it is offered none; declining needs no file */}
            {noFiles ? (
              <p>This key cannot open the document, so it cannot sign it. Ask your agency for a key that can.</p>
            ) : (
              <>
                {refusal("name")}
                <label className="field">
                  Type your full name
                  <input name="typed_name" autoComplete="off" required maxLength={TYPED_NAME_MAX} defaultValue={draft?.name} {...marked("name")} />
                </label>
                <p className="muted small">Type it as it appears above: {req.signer_name}.</p>
                {refusal("consent")}
                <label className="check">
                  <input type="checkbox" name="consent" required defaultChecked={draft?.agreed} {...marked("consent")} /> I agree to sign electronically and to use electronic records, as written above.
                </label>
                <button type="submit" name="intent" value="sign" className="primary">
                  Sign
                </button>
              </>
            )}
            {/* declining cannot be taken back, so it is two presses with the consequence between them; this works with scripts off */}
            <details className="ask" open={draft?.reason !== undefined}>
              <summary>Decline</summary>
              <p>{noFiles ? "Declining closes this request without this key having shown you the document. It cannot be undone." : "Declining closes this request. It cannot be undone."}</p>
              <label className="field">
                Why are you declining? (optional)
                <textarea name="reason" maxLength={500} rows={3} defaultValue={draft?.reason} />
              </label>
              <button type="submit" name="intent" value="decline" formNoValidate className="linkish">
                Yes, decline
              </button>
            </details>
          </form>
        </div>
      ) : null}
    </main>
  );
}
