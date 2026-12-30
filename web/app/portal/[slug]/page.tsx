import type { Metadata } from "next";
import { cookies } from "next/headers";
import { PORTAL_COOKIE, PORTAL_KEY_MAX, authorizePortal, readPortalSummary } from "@/lib/portal";
import { getDb } from "@/lib/server/db";
import { listSigningRequests } from "@/lib/esign";
import { portalSignIn, portalSignOut } from "./actions";

export const metadata: Metadata = { title: "Client portal" };
export const dynamic = "force-dynamic";

const WRONG_KEY = "That key does not open this portal. Paste the whole key your agency sent.";
// COPY-OK: two short sentences, so that nobody throws away a good key
const NOT_CHECKED = "The key could not be checked just now. Try again in a moment.";
const SIGN_IN_ERRORS: Record<string, string> = { "1": WRONG_KEY, "2": NOT_CHECKED };

/**
 * One client's portal. The slug is the one the proxy took from the Host header; the page
 * reaches this route only through that rewrite. Without a key for THIS tenant it shows the
 * sign-in form and nothing from the database, not even whether the subdomain belongs to a tenant.
 */
export default async function Page({
  params,
  searchParams,
}: {
  params: Promise<{ slug: string }>;
  searchParams: Promise<{ error?: string }>;
}) {
  const { slug } = await params;
  const { error } = await searchParams;

  let db;
  try {
    db = await getDb();
  } catch {
    return (
      <main>
        <h1>Client portal</h1>
        <p className="sub">The portal is not set up on this server. Ask your agency.</p>
      </main>
    );
  }

  const key = (await cookies()).get(PORTAL_COOKIE)?.value ?? "";
  const access = key ? await authorizePortal(db, slug, key) : null;

  if (!access || !access.ok) {
    // what is wrong with the key held now comes first; the address only ever picks one of the fixed sentences
    const problem = access && !access.ok ? (access.status === 503 ? NOT_CHECKED : WRONG_KEY) : (SIGN_IN_ERRORS[error ?? ""] ?? undefined);
    return (
      <main>
        <header className="top">
          <div>
            <h1>Client portal</h1>
            <p className="sub">Sign in with your viewer key.</p>
          </div>
        </header>
        {problem ? (
          <p className="error" role="alert">
            {problem}
          </p>
        ) : null}
        <div className="keygate">
          <ol className="steps">
            <li>Paste the viewer key your agency sent you.</li>
            <li>Press Open portal.</li>
            <li>Read your figures and sign any document that is waiting.</li>
          </ol>
          <form className="keygate-row" action={portalSignIn.bind(null, slug)}>
            <label className="field">
              Viewer key
              <input name="key" type="password" autoComplete="off" required maxLength={PORTAL_KEY_MAX} />
            </label>
            <button type="submit" className="primary">
              Open portal
            </button>
          </form>
        </div>
      </main>
    );
  }

  const summary = await readPortalSummary(db, access.tenant.id);
  const signing = await listSigningRequests(key);
  return (
    <main>
      <header className="top">
        <div>
          <h1>{access.tenant.name}</h1>
          <p className="sub">Signed in as {access.principal.role}.</p>
        </div>
        <form action={portalSignOut}>
          <button type="submit" className="linkish">
            Sign out
          </button>
        </form>
      </header>
      <p>{`${summary.snapshots} stored figures${summary.latestDay ? `, latest day ${summary.latestDay}` : ""}.`}</p>
      <h2>Documents to sign</h2>
      {!signing.ok ? (
        <div className="error">
          <span role="alert">Your documents could not be loaded.</span>
          <a href="/">Try again</a>
        </div>
      ) : signing.value.length === 0 ? (
        <p className="empty">No document is waiting. New ones show here.</p>
      ) : (
        <ul>
          {/* the ones still waiting for a signature come first */}
          {[...signing.value]
            .sort((a, b) => Number(b.status === "pending") - Number(a.status === "pending"))
            .map((r) => (
              <li key={r.id}>
                <a href={`/sign/${r.id}`}>{r.document_name}</a> ({r.status})
              </li>
            ))}
        </ul>
      )}
    </main>
  );
}
