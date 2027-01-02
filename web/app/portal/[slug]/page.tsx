import type { Metadata } from "next";
import { cookies } from "next/headers";
import { FocusHere } from "@/components/FocusHere";
import { KpiCard } from "@/components/KpiCard";
import { TrendChart } from "@/components/TrendChart";
import { DOWNLOADS_OFF, LATER_MONTH, mayReadMonth } from "@/lib/key-limits";
import { PORTAL_COOKIE, PORTAL_KEY_MAX, authorizePortal, readPortalMonth, readPortalSearch, readPortalSummary } from "@/lib/portal";
import { getDb } from "@/lib/server/db";
import { SIGN_STATUS_TEXT, listSigningRequests, namedDocument, signInNext, type SigningSummary } from "@/lib/esign";
import { SigningDates } from "@/components/LocalTime";
import { monthDays, shiftDay } from "@/lib/kpis";
import { dayWords } from "@/lib/history";
import { displayAmount, monthName, namedDollar } from "@/lib/report/format";
import { columnChange, comparedFigure, wide, type Column } from "@/lib/report/wide";
import { WideTable } from "@/components/WideTable";
import { plural } from "@/lib/messages";

export const metadata: Metadata = { title: "Client portal" };
export const dynamic = "force-dynamic";

const WRONG_KEY = "That key does not open this portal. Paste the whole key your agency sent. If you did, it may have expired or been turned off: ask your agency for a new one.";
// COPY-OK: two short sentences, so that nobody throws away a good key
const NOT_CHECKED = "The key could not be checked just now. Try again in a moment.";
const SIGN_IN_ERRORS: Record<string, string> = {
  "1": WRONG_KEY,
  "2": NOT_CHECKED,
  "3": "Your signature was not recorded. Sign in again to go back to the document.",
  "4": "Your answer was not recorded. Sign in again to go back to the document.",
};

/** Said before what is wrong with the key, when the press that found it out was a signature or an answer. */
const LOST: Record<string, string> = { "3": "Your signature was not recorded. ", "4": "Your answer was not recorded. " };

const titleOf = (column: Column, columns: readonly Column[]): string =>
  columns.filter((c) => c.metricKey === column.metricKey).length > 1 ? `${column.label} (${column.currency})` : namedDollar(column.label, column, columns);

function Documents({ requests, all }: { requests: readonly SigningSummary[]; all: readonly SigningSummary[] }) {
  return (
    <ul>
      {requests.map((r) => (
        <li key={r.id}>
          {/* a name two documents share, in either list, is numbered, so that two links are not the same words */}
          <a href={`/sign/${r.id}`}>{namedDocument(r, all)}</a> ({SIGN_STATUS_TEXT[r.status]}) <span className="muted small"><SigningDates request={r} /></span>
        </li>
      ))}
    </ul>
  );
}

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
  searchParams: Promise<{ error?: string; month?: string; next?: string; q?: string }>;
}) {
  const { slug } = await params;
  const { error, month: asked, next: wanted, q } = await searchParams;
  const next = signInNext(wanted);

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
    const held = access && !access.ok ? (access.status === 503 ? NOT_CHECKED : WRONG_KEY) : undefined;
    const problem = held ? `${LOST[error ?? ""] ?? ""}${held}` : (SIGN_IN_ERRORS[error ?? ""] ?? undefined);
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
            {next ? <input type="hidden" name="next" value={next} /> : null}
            <label className="field">
              Viewer key
              <input name="key" type="password" autoComplete="off" required maxLength={PORTAL_KEY_MAX} autoFocus aria-invalid={held === WRONG_KEY || problem === WRONG_KEY || undefined} aria-describedby={problem ? "key-problem" : undefined} />
            </label>
            <button type="submit" className="primary">
              Open portal
            </button>
          </form>
        </div>
      </main>
    );
  }

  const stored = await readPortalSummary(db, access.tenant.id);
  // a key may start at a later month than the figures do
  const summary = { ...stored, months: stored.months.filter((m) => mayReadMonth(access.principal.reportsFrom, m)) };
  const signing = await listSigningRequests(key);
  const search = await readPortalSearch(db, access.tenant.id, typeof q === "string" ? q : "", access.principal.reportsFrom);
  const today = new Date().toISOString().slice(0, 10);
  // the searches start at the key's first month when that is later than 28 days back
  const searchFloor = access.principal.reportsFrom ? `${access.principal.reportsFrom}-01` : "";
  const searchedSince = searchFloor > shiftDay(today, -28) ? `since ${dayWords(searchFloor)}` : "in 28 days";
  const month = summary.months.find((m) => m === asked) ?? summary.months[0];
  const report = month ? await readPortalMonth(db, access.tenant.id, month, today, access.principal.reportsFrom) : undefined;
  const figures = report ? wide(report.daily, report.totals) : undefined;
  const days = report ? monthDays(report.month, today) : [];
  const byDate = new Map(figures?.rows.map((r) => [r.date, r.cells]));
  // the two figures worth a picture, each in every currency it is held in
  const charted = figures?.columns.flatMap((column, i) => (column.metricKey === "gross_sales" || column.metricKey === "orders" ? [{ column, i }] : [])) ?? [];
  const waiting = signing.ok ? signing.value.filter((r) => r.status === "pending") : [];
  const finished = signing.ok ? signing.value.filter((r) => r.status !== "pending") : [];
  // what changes are against is said only where some card shows one: earlier days that sold nothing give none
  const changed = !!figures?.columns.some((column) => columnChange(column, report?.comparison) !== undefined);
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
      {waiting.length > 0 ? (
        // said at the top, since the list itself is below every figure
        <p className="ok-note">
          <a href="#waiting">{waiting.length === 1 ? "1 document is waiting for your signature" : `${waiting.length} documents are waiting for your signature`}</a>
          {access.principal.downloads === false ? " Downloads are off for this key, so it cannot sign." : null}
        </p>
      ) : null}
      {search.top.length > 0 ? (
        <section aria-labelledby="searches">
          <h2 id="searches">What people searched to find you</h2>
          <ul>
            {search.top.map((row) => (
              <li key={row.query}>
                {row.query} <span className="muted small">{plural(row.clicks, "click")} from {plural(row.impressions, "showing")} {searchedSince}</span>
              </li>
            ))}
          </ul>
          <form className="controls" method="get" action="/#searches">
            {/* the month chosen below is kept while searching */}
            {report && typeof month === "string" ? <input type="hidden" name="month" value={report.month} /> : null}
            <label className="field">
              Searches like
              <input type="search" name="q" defaultValue={typeof q === "string" ? q : ""} maxLength={300} />
            </label>
            <button type="submit" className="primary">
              Find
            </button>
          </form>
          {search.like.length > 0 ? (
            <ul aria-label="Searches like yours">
              {search.like.map((query) => (
                <li key={query}>{query}</li>
              ))}
            </ul>
          ) : typeof q === "string" && q.trim() ? (
            <FocusHere key={q} place="#searches">Nothing like {q.trim()}.</FocusHere>
          ) : null}
        </section>
      ) : null}
      <h2 id="figures">Your figures</h2>
      {!report || !figures ? (
        <p className="empty">{stored.months.length > 0 ? LATER_MONTH : "No figures are stored yet."} Ask your agency.</p>
      ) : (
        <>
          <form className="controls" method="get" action="/#figures">
            {typeof q === "string" && q.trim() ? <input type="hidden" name="q" value={q} /> : null}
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
            {report.partial ? ` This month holds ${report.partial}.` : ""}
            {report.late ? ` ${report.late}` : ""}
            {changed && report.comparison ? ` Each change is against ${report.comparison.against}.` : ""}
            {report.comparison?.unread ? ` ${report.comparison.unread}` : ""}
            {changed && report.comparison?.days ? ` It is the change for ${report.comparison.days}${report.comparison.why === "history" ? "" : ", since today is not complete"}.` : ""}
          </p>
          <div className="cards">
            {figures.columns.map((column, i) => {
              const total = figures.totals[i];
              const change = columnChange(column, report.comparison);
              const figure = total === undefined ? undefined : comparedFigure(column, report.comparison, total);
              // the card holds every stored day and a running month's change does not, so the figure the change is of is said with it
              const of = figure === undefined ? "" : ` for ${report.comparison?.days} (${displayAmount(figure, column.unit, column.currency)})`;
              return (
                <KpiCard
                  key={column.id}
                  label={titleOf(column, figures.columns)}
                  value={total === undefined ? null : displayAmount(total, column.unit, column.currency)}
                  change={change ? `${change.charAt(0).toUpperCase()}${change.slice(1)}${of}` : undefined}
                />
              );
            })}
          </div>
          {access.principal.downloads === false ? (
            <p className="muted">{DOWNLOADS_OFF}</p>
          ) : (
            <p>
              Download the {monthName(report.month)} report: <a href={`/report?month=${report.month}&format=pdf`}>PDF</a>, <a href={`/report?month=${report.month}&format=csv`}>CSV</a> or{" "}
              <a href={`/report?month=${report.month}&format=xlsx`}>Excel</a>
            </p>
          )}
          <div className="trends">
            {charted.map(({ column, i }) => (
              <TrendChart
                key={column.id}
                title={titleOf(column, figures.columns)}
                days={days}
                values={days.map((day) => {
                  const value = byDate.get(day)?.[i];
                  return value === undefined ? undefined : Number(value);
                })}
                before={days.map(() => undefined)}
                format={(value) => displayAmount(BigInt(value), column.unit, column.currency)}
                today={report.unfinished?.partialDay}
              />
            ))}
          </div>
          {report.unfinished?.partialDay && charted.length > 0 ? <p className="muted small">Today&apos;s bar is an outline, since the day is not over.</p> : null}
          <h2>Day by day</h2>
          <WideTable label="Daily figures, scrollable" wrap="table-wrap days">
            <table>
              <thead>
                <tr>
                  <th scope="col">Day</th>
                  {figures.columns.map((column) => (
                    <th key={column.id} scope="col">
                      {titleOf(column, figures.columns)}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {[...figures.rows, { date: "Total", cells: figures.totals }].map((r) => (
                  <tr key={r.date}>
                    <th scope="row">
                      {r.date}
                      {r.date === today ? <span className="muted so-far"> today, so far</span> : null}
                      {report.unreadFrom && (r.date === "Total" ? report.unreadFrom < today : r.date >= report.unreadFrom && r.date !== today) ? <span className="muted so-far"> not read in full</span> : null}
                    </th>
                    {figures.columns.map((column, i) => {
                      const value = r.cells[i];
                      return <td key={column.id}>{value === undefined ? "-" : displayAmount(value, column.unit, column.currency)}</td>;
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </WideTable>
        </>
      )}
      <h2>Documents to sign</h2>
      {!signing.ok ? (
        <div className="error">
          <span role="alert">Your documents could not be loaded.</span>
          <a href="/">Try again</a>
        </div>
      ) : (
        <>
          {/* what still needs a signature is kept apart from what is over */}
          {waiting.length === 0 ? (
            <p className="empty">No document is waiting. New ones show here.</p>
          ) : (
            <>
              <h3 id="waiting">Waiting for your signature</h3>
              <Documents requests={waiting} all={[...waiting, ...finished]} />
            </>
          )}
          {finished.length > 0 ? (
            <>
              <h3>Finished</h3>
              <Documents requests={finished} all={[...waiting, ...finished]} />
            </>
          ) : null}
        </>
      )}
    </main>
  );
}
