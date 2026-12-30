import type { Metadata } from "next";
import { cookies, headers } from "next/headers";
import { PORTAL_COOKIE, authorizePortal } from "@/lib/portal";
import { SIGN_DRAFT_COOKIE, TYPED_NAME_MAX, isRequestId, openSigningRequest, readSignDraft, refusalMessage, signDoneText, signErrorField, signErrorText, signingOutcome } from "@/lib/esign";
import { utcStamp } from "@/lib/messages";
import { getDb } from "@/lib/server/db";

export const metadata: Metadata = { title: "Sign a document" };
export const dynamic = "force-dynamic";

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
  const problem = signErrorText(error, req.status);
  const said = signDoneText(done, req.status);
  const draft = problem ? readSignDraft(jar.get(SIGN_DRAFT_COOKIE)?.value) : undefined;
  // after a post the person is put where the answer is: the box to correct, or the sentence that says what happened
  const faulty = problem && req.status === "pending" ? signErrorField(error) : null;
  const marked = (field: "name" | "consent") => (faulty === field ? { autoFocus: true, "aria-invalid": true, "aria-describedby": "sign-problem" } : {});
  return (
    <main>
      <header className="top">
        <div>
          <h1>{req.document_name}</h1>
          <p className="sub">
            For {req.signer_name}. Status: {req.status}. {req.status === "pending" ? `Expires ${utcStamp(req.expires_at)}.` : signingOutcome({ ...req, signed_at: req.signature?.signed_at })}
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
      {problem ? (
        <p id="sign-problem" className="error" role="alert" tabIndex={-1} autoFocus={faulty === null}>
          {problem}
        </p>
      ) : null}
      <p>
        Document fingerprint (SHA-256): <code>{req.document_sha256}</code> ({req.document_bytes} bytes). <a href={`/sign/${id}/document`}>Download the document</a>
      </p>
      <h2>Consent</h2>
      <pre style={{ whiteSpace: "pre-wrap" }}>{req.consent_text}</pre>
      {req.status === "withdrawn" ? <p>The sender withdrew this request. There is nothing to sign.</p> : null}
      {req.signature ? (
        <p>
          Signed by {req.signature.signer_name_typed} at {utcStamp(req.signature.signed_at)}. Signature hash: <code>{req.signature.signature_hash}</code>
        </p>
      ) : null}
      {req.signature ? (
        <p>
          Keep your copy: <a href={`/sign/${id}/document`}>the signed document</a>, <a href={`/sign/${id}/certificate`}>the certificate</a> and{" "}
          <a href={`/sign/${id}/certificate?format=json`}>the certificate data (JSON)</a>
        </p>
      ) : null}
      {req.status === "pending" ? (
        <div className="keygate">
          <form method="post" action={`/sign/${id}/submit`}>
            <input type="hidden" name="consent_version" value={req.consent_version} />
            <input type="hidden" name="document_sha256" value={req.document_sha256} />
            <label className="field">
              Type your full name
              <input name="typed_name" autoComplete="off" required maxLength={TYPED_NAME_MAX} defaultValue={draft?.name} {...marked("name")} />
            </label>
            <p className="muted small">Type it as it appears above: {req.signer_name}.</p>
            <label className="check">
              <input type="checkbox" name="consent" required defaultChecked={draft?.agreed} {...marked("consent")} /> I agree to sign electronically and to use electronic records, as written above.
            </label>
            <button type="submit" name="intent" value="sign" className="primary">
              Sign
            </button>
            {/* declining cannot be taken back, so it is two presses with the consequence between them; this works with scripts off */}
            <details className="ask">
              <summary>Decline</summary>
              <p>Declining closes this request. It cannot be undone.</p>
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
