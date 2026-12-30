import type { Metadata } from "next";
import { cookies } from "next/headers";
import { KpiCard } from "@/components/KpiCard";
import { PORTAL_COOKIE, PORTAL_KEY_MAX, authorizePortal, readPortalMonth, readPortalSummary } from "@/lib/portal";
import { getDb } from "@/lib/server/db";
import { listSigningRequests, signingDates } from "@/lib/esign";
import { displayAmount, monthName } from "@/lib/report/format";
import { columnChange, wide } from "@/lib/report/wide";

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
  searchParams: Promise<{ error?: string; month?: string }>;
}) {
  const { slug } = await params;
  const { error, month: asked } = await searchParams;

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
          <p id="key-problem" className="error" role="alert">
            {problem}
          </p>
        ) : null}
        <div className="keygate">
          <ol className="steps">
            <li>Paste the viewer key your agency sent you.</li>
            <li>Press Open portal.</li>
            <li>Read your figures, download a report and sign any document that is waiting.</li>
          </ol>
          <form className="keygate-row" method="post" action="/session">
            <label className="field">
              Viewer key
              <input name="key" type="password" autoComplete="off" required maxLength={PORTAL_KEY_MAX} autoFocus aria-invalid={problem === WRONG_KEY || undefined} aria-describedby={problem ? "key-problem" : undefined} />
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
  const month = summary.months.find((m) => m === asked) ?? summary.months[0];
  const today = new Date().toISOString().slice(0, 10);
  const report = month ? await readPortalMonth(db, access.tenant.id, month, today) : undefined;
  const figures = report ? wide(report.daily, report.totals) : undefined;
  return (
    <main>
      <header className="top">
        <div>
          <h1>{access.tenant.name}</h1>
          <p className="sub">Signed in as {access.principal.role}.</p>
        </div>
        <form method="post" action="/session">
          <input type="hidden" name="intent" value="signout" />
          <button type="submit" className="linkish">
            Sign out
          </button>
        </form>
      </header>
      <h2>Your figures</h2>
      {!report || !figures ? (
        <p className="empty">No figures are stored yet. Ask your agency.</p>
      ) : (
        <>
          <form className="controls" method="get" action="/">
            <label className="field">
              Month
              <select name="month" defaultValue={report.month}>
                {summary.months.map((m) => (
                  <option key={m} value={m}>
                    {monthName(m)}
                  </option>
                ))}
              </select>
            </label>
            <button type="submit" className="primary">
              Show
            </button>
          </form>
          <p className="sub">
            {today.startsWith(report.month) ? `${monthName(report.month)} so far, latest day ${summary.latestDay}.` : `${monthName(report.month)}.`}
            {report.comparison ? ` Each change is against ${report.comparison.against}.` : ""}
          </p>
          <div className="cards">
            {figures.columns.map((column, i) => {
              const total = figures.totals[i];
              const change = columnChange(column, report.comparison);
              const two = figures.columns.filter((c) => c.metricKey === column.metricKey).length > 1;
              return (
                <KpiCard
                  key={column.id}
                  label={two ? `${column.label} (${column.currency})` : column.label}
                  value={total === undefined ? null : displayAmount(total, column.unit, column.currency)}
                  change={change ? change.charAt(0).toUpperCase() + change.slice(1) : undefined}
                />
              );
            })}
          </div>
          <p>
            Download the {monthName(report.month)} report: <a href={`/report?month=${report.month}&format=pdf`}>PDF</a>, <a href={`/report?month=${report.month}&format=csv`}>CSV</a> or{" "}
            <a href={`/report?month=${report.month}&format=xlsx`}>Excel</a>
          </p>
        </>
      )}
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
                <a href={`/sign/${r.id}`}>{r.document_name}</a> ({r.status}) <span className="muted small">{signingDates(r)}</span>
              </li>
            ))}
        </ul>
      )}
    </main>
  );
}
