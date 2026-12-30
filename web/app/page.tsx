"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { KeyGate } from "@/components/KeyGate";
import { KpiCard } from "@/components/KpiCard";
import { TrendChart } from "@/components/TrendChart";
import { Waiting } from "@/components/Waiting";
import { SyncButton } from "@/components/SyncButton";
import { isViewer, useAccount, type Account } from "@/lib/account";
import { WindowPicker } from "@/components/WindowPicker";
import {
  api,
  ApiError,
  errorText,
  formatCount,
  formatMoney,
  relativeAge,
  type Connection,
  type KpiResponse,
  type SyncRun,
} from "@/lib/api";
import { byDay, changeText, compare, daysCsv, METRICS, shiftDay, sortDays, totals, type DaySort } from "@/lib/kpis";
import { keep, recall } from "@/lib/remember";
import { saveText } from "@/lib/report/download";

/**
 * The dashboard.
 *
 * It reads the API, which reads Postgres. It never touches Shopify, which is the
 * property the whole architecture exists for, and the "synced" line makes that
 * visible instead of implying the figures are live.
 */
type View = { days: number; selected: string | null };
const VIEW = "dashboard-view";
const WINDOWS = [7, 30, 90];

function isView(v: unknown): v is View {
  const x = v as View;
  return typeof x === "object" && x !== null && WINDOWS.includes(x.days) && (x.selected === null || typeof x.selected === "string");
}

async function checkKey(): Promise<Account> {
  try {
    const me = await api.me();
    return { state: "ok", role: me.role, name: me.account, slug: me.slug };
  } catch (err) {
    return err instanceof ApiError && (err.status === 401 || err.status === 403) ? { state: "refused" } : { state: "unchecked" };
  }
}

export default function Page() {
  const [days, setDays] = useState(7);
  const [connections, setConnections] = useState<Connection[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [data, setData] = useState<KpiResponse | null>(null);
  const [runs, setRuns] = useState<SyncRun[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  // False until the remembered window is read, so the first call already asks for it.
  const [ready, setReady] = useState(false);
  const [signedIn, setSignedIn] = useState(false);
  const [apiKey, setApiKey] = useState<string | null>(null);
  const [keyNumber, setKeyNumber] = useState(0);
  const [sort, setSort] = useState<DaySort>({ key: "day", descending: true });
  const [failedOnly, setFailedOnly] = useState(false);
  // The newest request. An answer to an older one (another window, or a key since signed out) is dropped.
  const latest = useRef(0);

  useEffect(() => {
    const kept = recall(VIEW, isView);
    if (kept) {
      setDays(kept.days);
      setSelected(kept.selected);
    }
    setReady(true);
  }, []);

  useEffect(() => {
    if (ready) keep(VIEW, { days, selected });
  }, [ready, days, selected]);

  const load = useCallback(async () => {
    const mine = ++latest.current;
    setError(null);
    const stored = window.localStorage.getItem("apiKey");
    const hasKey = Boolean(stored);
    setSignedIn(hasKey);
    setApiKey(stored);
    if (!hasKey) {
      // Nothing to ask for yet: the key box says what is needed, so no error is raised over it.
      setData(null);
      setRuns([]);
      setConnections([]);
      setLoading(false);
      return;
    }
    setLoading(true);
    try {
      const [k, c, r] = await Promise.all([
        api.kpis(days, selected ?? undefined),
        api.connections(),
        api.runs(),
      ]);
      if (mine !== latest.current) return;
      setData(k);
      setConnections(c.connections);
      setRuns(r.runs);
      // A remembered connection this key does not have is let go.
      if (selected && !c.connections.some((x) => x.id === selected)) setSelected(null);
    } catch (err) {
      if (mine !== latest.current) return;
      // Figures from an earlier window must not stay on screen under an error.
      setData(null);
      setRuns([]);
      setError(errorText(err, "Could not reach the server. Check your connection, then try again."));
    } finally {
      if (mine === latest.current) setLoading(false);
    }
  }, [days, selected]);

  useEffect(() => {
    if (ready) void load();
  }, [ready, load]);

  // A new key, or a sign out: nothing read with the old one stays.
  function keyChanged() {
    setData(null);
    setRuns([]);
    setConnections([]);
    setSelected(null);
    setKeyNumber((n) => n + 1);
    void load();
  }

  const t = data ? totals(data.points) : {};
  const syncTargets = connections.filter((c) => !selected || c.id === selected).map((c) => ({ id: c.id, name: c.display_name ?? c.external_account }));
  const rows = data ? sortDays(byDay(data.points), sort) : [];
  const today = data?.today ?? null;
  const all = data ? [...(data.earlier_points ?? []), ...data.points] : [];
  const moved = data && today ? compare(all, today, data.window_days) : null;
  // the chart's days are the window's own, with the same day one window earlier behind each
  const chartDays = data && today ? Array.from({ length: data.window_days }, (_, i) => shiftDay(today, i - data.window_days + 1)) : [];
  const figures = new Map(byDay(all).map((r) => [r.day, r.values]));
  const series = (metric: string, back = 0) => chartDays.map((day) => figures.get(shiftDay(day, -back))?.[metric]?.value_numeric);
  const account = useAccount(apiKey, checkKey);
  const slug = account.state === "ok" && account.slug ? `${account.slug}-` : "";
  const failed = runs.filter((r) => r.status === "failed");
  const shownRuns = failedOnly && failed.length > 0 ? failed : runs;
  const sortBy = (key: string) => setSort((s) => ({ key, descending: s.key === key ? !s.descending : true }));
  const columns = [{ key: "day", label: "Day" }, ...METRICS];

  return (
    <main>
      <header className="top">
        <div>
          <h1>Analytics</h1>
          {/* Staleness stated up front. The numbers are as old as the last sync
              and pretending otherwise is the failure this design prevents. */}
          <p className="sub">
            Orders and sales as stored.
            {data ? ` ${!selected && connections.length > 1 ? "Oldest last sync" : "Last sync"} ${relativeAge(data.last_synced_at)}.` : ""}
          </p>
        </div>
        <div className="controls">
          <Link href="/reports" className="linkish">
            Reports
          </Link>
          <Link href="/inventory" className="linkish">
            Inventory
          </Link>
          <Link href="/signing" className="linkish">
            Signing
          </Link>
          <label className="field">
            <span>Connection</span>
            <select
              value={selected ?? ""}
              onChange={(e) => setSelected(e.target.value || null)}
            >
              <option value="">All connections</option>
              {connections.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.display_name ?? c.external_account} ({c.platform})
                </option>
              ))}
            </select>
          </label>
          <WindowPicker
            value={days}
            options={WINDOWS}
            onChange={setDays}
            disabled={loading}
          />
          {isViewer(account) ? null : <SyncButton key={keyNumber} targets={syncTargets} days={days} onAccepted={() => void load()} />}
        </div>
      </header>

      <KeyGate
        onSet={keyChanged}
        next="Pick a date range. An admin or operator key can also press Sync now."
        account={account}
        readOnly="A viewer key cannot start a sync; an admin or operator key can."
      />

      {error ? (
        <div className="error">
          <span role="alert">{error}</span>
          <button type="button" className="linkish" onClick={() => void load()}>
            Try again
          </button>
        </div>
      ) : null}
      {loading && signedIn ? <Waiting what="Loading the stored figures" /> : null}

      <section className="cards">
        {METRICS.map((spec) => {
          const cell = t[spec.key];
          const value =
            !cell || cell.value === null
              ? null
              : spec.kind === "money"
                ? formatMoney(cell.value, cell.currency)
                : formatCount(cell.value);
          return (
            <KpiCard
              key={spec.key}
              label={spec.label}
              value={value}
              loading={loading && !data && signedIn}
              change={moved ? changeText(moved.current[spec.key]?.value, moved.previous[spec.key]?.value, data?.window_days ?? 0) : undefined}
              hint={
                cell?.mixed
                  ? "held in more than one currency: choose one connection"
                  : spec.key === "avg_order_value"
                  ? "gross sales divided by orders"
                  : spec.key !== "customers"
                    ? undefined
                    : data && value === null
                      ? "no buyer counts are stored for this window"
                      : "an average day; days cannot be added up"
              }
            />
          );
        })}
      </section>
      {moved ? <p className="muted small">Each change compares the last {data?.window_days} full days with the {data?.window_days} before them. Today is left out.</p> : null}

      {data && today && rows.length > 0 ? (
        <section aria-labelledby="trend">
          <h2 id="trend">Trend</h2>
          <div className="trends">
            {METRICS.filter((m) => m.key === "gross_sales" || m.key === "orders").map((m) => {
              const currency = data.points.find((p) => p.metric_key === m.key && p.currency)?.currency ?? null;
              return (
                <TrendChart
                  key={m.key}
                  title={m.label}
                  days={chartDays}
                  values={series(m.key)}
                  before={series(m.key, data.window_days)}
                  format={(v) => (m.kind === "money" ? formatMoney(v, currency) : formatCount(v))}
                  today={today}
                />
              );
            })}
          </div>
          <p className="muted small">The pale bars are the same days one period earlier. Today's bar is an outline, since the day is not over.</p>
        </section>
      ) : null}

      <section>
        <h2>By day</h2>
        {!signedIn ? (
          <p className="empty">Your orders and sales for each day show here once you add your key above.</p>
        ) : loading && !data ? (
          <p className="empty">Loading.</p>
        ) : !data ? (
          <p className="empty">The daily figures could not be loaded.</p>
        ) : rows.length === 0 ? (
          <div className="empty">
            <p>No stored data for this window. Run a sync, or widen the range.</p>
            {connections.length === 0 ? <p>No store is connected to this account yet, so an admin connects one first.</p> : null}
            {days < 90 ? (
              <button type="button" className="primary" onClick={() => setDays(90)}>
                Show 90 days
              </button>
            ) : null}
          </div>
        ) : (
          <>
            <p className="table-tools">
              <span className="muted">Press a column name to sort.</span>
              <button type="button" className="linkish" onClick={() => saveText(daysCsv(rows), `analytics-${slug}by-day-${days}-days.csv`, "text/csv; charset=utf-8")}>
                Download CSV
              </button>
            </p>
            <div className="table-wrap" tabIndex={0} role="region" aria-label="Daily figures, scrollable">
              <table>
                <thead>
                  <tr>
                    {columns.map((c) => (
                      <th key={c.key} aria-sort={sort.key === c.key ? (sort.descending ? "descending" : "ascending") : undefined}>
                        <button type="button" className="sort" onClick={() => sortBy(c.key)}>
                          {c.label}
                          <span aria-hidden="true">{sort.key === c.key ? (sort.descending ? " ▼" : " ▲") : ""}</span>
                        </button>
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {rows.map((row) => (
                    <tr key={row.day}>
                      <td>
                        {row.day}
                        {row.day === today ? <span className="muted"> today, so far</span> : null}
                      </td>
                      {METRICS.map((m) => {
                        const p = row.values[m.key];
                        if (!p) return <td key={m.key} className="muted">-</td>;
                        return (
                          <td key={m.key}>
                            {m.kind === "money"
                              ? formatMoney(p.value_numeric, p.currency)
                              : formatCount(p.value_numeric)}
                          </td>
                        );
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </section>

      <section>
        <h2>Recent syncs</h2>
        {/* Exposed on purpose. "The number looks wrong" is unanswerable without a
            run log, and hiding failures does not make them stop happening. */}
        {failed.length > 0 ? (
          <p className="table-tools">
            <label className="check">
              <input type="checkbox" checked={failedOnly} onChange={(e) => setFailedOnly(e.target.checked)} />
              Only the {failed.length} that failed
            </label>
          </p>
        ) : null}
        <div className="table-wrap" tabIndex={0} role="region" aria-label="Sync log, scrollable">
          <table>
            <thead>
              <tr>
                <th>Started (UTC)</th>
                <th>Started by</th>
                <th>Status</th>
                <th>Rows saved</th>
                <th>Store requests</th>
                <th>Rate limit waits</th>
                <th>Error</th>
              </tr>
            </thead>
            <tbody>
              {shownRuns.length === 0 ? (
                <tr>
                  <td colSpan={7} className="muted">
                    {loading && signedIn ? "Loading." : error ? "The sync log could not be loaded." : "No syncs recorded yet."}
                  </td>
                </tr>
              ) : (
                shownRuns.map((r) => (
                  <tr key={r.id}>
                    <td>{r.started_at?.replace("T", " ").slice(0, 16) ?? "-"}</td>
                    <td>{r.trigger}</td>
                    <td className={r.status === "failed" ? "bad" : ""}>{r.status}</td>
                    <td>{r.rows_written}</td>
                    <td>{r.api_calls}</td>
                    <td>{r.throttle_waits}</td>
                    <td className="muted">{r.error_detail ?? ""}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </section>
    </main>
  );
}