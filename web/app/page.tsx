"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { KeyGate } from "@/components/KeyGate";
import { KpiCard } from "@/components/KpiCard";
import { hasCore, otherPoints, OtherFigures } from "@/components/OtherFigures";
import { DeliveriesPanel } from "@/components/DeliveriesPanel";
import { SearchPanel } from "@/components/SearchPanel";
import { TrendChart } from "@/components/TrendChart";
import { Waiting } from "@/components/Waiting";
import { SyncButton } from "@/components/SyncButton";
import { DisputesDue } from "@/components/DisputesDue";
import { StockShort } from "@/components/StockShort";
import { PostsFailed } from "@/components/PostsFailed";
import { MailProblem } from "@/components/MailProblem";
import { PausedSyncs } from "@/components/PausedSyncs";
import { PLATFORM_NAMES, SALES_PLATFORMS } from "@/lib/platforms";
import { isViewer, mayDownload, mayWrite, useAccount, type Account } from "@/lib/account";
import { WindowPicker } from "@/components/WindowPicker";
import { SiteNav } from "@/components/SiteNav";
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
import { announce } from "@/lib/announce";
import { useFailure } from "@/lib/failure";
import { intoView } from "@/lib/focus";
import { dayWords, firstDayStored, daysIn, lastMonths, spanWords, syncReach, HALF_A_MONTH, SYNC_MAX_DAYS, lateWords, listWords, neverReadWords, rangeWords } from "@/lib/history";
import { byDay, changeText, compare, compareMonth, dayNote, daysCsv, fileSpan, heldCurrencies, METRICS, moneyByCurrency, monthBefore, monthDays, shiftDay, sortDays, totals, type DaySort } from "@/lib/kpis";
import { monthName } from "@/lib/report/format";
import { mayReadMonth } from "@/lib/key-limits";
import { keep, recall } from "@/lib/remember";
import { connectionSlug, saveText } from "@/lib/report/download";
import { runProblem } from "@/lib/sync-words";
import { WideTable } from "@/components/WideTable";

/**
 * The dashboard.
 *
 * It reads the API, which reads Postgres. It never touches Shopify, which is the
 * property the whole architecture exists for, and the "synced" line makes that
 * visible instead of implying the figures are live.
 */
type View = { days: number; selected: string | null; month?: string | null };
const VIEW = "dashboard-view";
const WINDOWS = [7, 30, 90];
const MONTH = /^\d{4}-(0[1-9]|1[0-2])$/;

function isView(v: unknown): v is View {
  const x = v as View;
  return typeof x === "object" && x !== null && WINDOWS.includes(x.days) && (x.selected === null || typeof x.selected === "string") && (x.month === undefined || x.month === null || MONTH.test(x.month));
}

async function checkKey(): Promise<Account> {
  try {
    const me = await api.me();
    return { state: "ok", role: me.role, name: me.account, slug: me.slug, downloads: me.downloads, reportsFrom: me.reports_from };
  } catch (err) {
    return err instanceof ApiError && (err.status === 401 || err.status === 403) ? { state: "refused" } : { state: "unchecked" };
  }
}

export default function Page() {
  const [days, setDays] = useState(7);
  // a calendar month when one is chosen, which then stands in place of the last N days
  const [month, setMonth] = useState<string | null>(null);
  const [connections, setConnections] = useState<Connection[]>([]);
  const [connectionsUnread, setConnectionsUnread] = useState(false);
  const [selected, setSelected] = useState<string | null>(null);
  // the figures with the window, month and connection they were read for: figures of another period are never shown under this one's name
  const [answer, setData] = useState<{ view: string; figures: KpiResponse } | null>(null);
  const [runs, setRuns] = useState<SyncRun[]>([]);
  // the sync log is a side table: its own failure is said there and takes nothing else off the page
  const [runsUnread, setRunsUnread] = useState(false);
  // drawn again twice a minute, so that "13 min ago" goes on counting on a page left open
  const [, setTick] = useState(0);
  useEffect(() => {
    const timer = setInterval(() => setTick((n) => n + 1), 30_000);
    return () => clearInterval(timer);
  }, []);
  const [error, setError] = useFailure();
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
  // a reading the person asked for is under way: one made on coming back to the tab waits its turn
  const reading = useRef(false);

  useEffect(() => {
    const kept = recall(VIEW, isView);
    if (kept) {
      setDays(kept.days);
      setSelected(kept.selected);
      setMonth(kept.month ?? null);
    }
    setReady(true);
  }, []);

  useEffect(() => {
    if (ready) keep(VIEW, { days, selected, month });
  }, [ready, days, selected, month]);

  const view = `${days} ${selected ?? ""} ${month ?? ""}`;
  const data = answer?.view === view ? answer.figures : null;
  // true from the moment the period changes until its own answer, or its failure, is in
  const waiting = loading || (answer !== null && data === null);

  // syncs that ended while the page was open
  const [syncs, setSyncs] = useState(0);
  /** `quiet` is a reading nobody asked for: it says nothing, and a failed one leaves what is on screen. */
  const load = useCallback(async (again?: boolean, quiet?: boolean) => {
    const mine = ++latest.current;
    // pressed "Try again": the sentence and its button stay until the answer, so the keyboard is not thrown to the top
    if (!again && !quiet) setError(null);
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
    if (!quiet) {
      reading.current = true;
      setLoading(true);
    }
    try {
      const [k, c, r] = await Promise.all([
        api.kpis(days, selected ?? undefined, month ?? undefined),
        api.connections().catch(() => null),
        api.runs(selected ?? undefined).catch(() => null),
      ]);
      if (mine !== latest.current) return;
      setError(null);
      setData({ view: `${days} ${selected ?? ""} ${month ?? ""}`, figures: k });
      // said aloud, since a screen reader is not told that the figures on the page changed
      const period = month ? monthName(month) : `the last ${days} days`;
      // a side list that could not be read is said with them, or "loaded" is all that a press of its Try again answers
      const missed = [c ? "" : " The connection list could not be loaded.", r ? "" : " The sync log could not be loaded."].join("");
      if (!quiet) announce(`${k.points.length > 0 ? `Figures loaded for ${period}.` : `No stored data for ${period}.`}${missed}`);
      // a list read before stays when it cannot be read again
      if (c) setConnections(c.connections);
      if (c || !quiet) setConnectionsUnread(c === null);
      if (r || !quiet) {
        setRuns(r?.runs ?? []);
        setRunsUnread(r === null);
      }
      // A remembered connection this key does not have is let go.
      if (selected && c && !c.connections.some((x) => x.id === selected)) setSelected(null);
    } catch (err) {
      if (mine !== latest.current || quiet) return;
      // Figures from an earlier window must not stay on screen under an error.
      setData(null);
      setRuns([]);
      setError(errorText(err, "Could not reach the server. Check your connection, then try again."), again);
    } finally {
      if (mine === latest.current) {
        reading.current = false;
        setLoading(false);
      }
    }
  }, [days, selected, month, setError]);

  useEffect(() => {
    if (ready) void load();
  }, [ready, load]);

  // a sync may have ended while the tab was out of sight, and the age of the last one would go on counting from the old reading
  useEffect(() => {
    const seen = () => {
      if (ready && document.visibilityState === "visible" && !reading.current) void load(false, true);
    };
    document.addEventListener("visibilitychange", seen);
    return () => document.removeEventListener("visibilitychange", seen);
  }, [ready, load]);

  // every reading follows a press or the opening of the page, and its failure is said above what was pressed, which can be screens down
  const failedBox = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (error) intoView(failedBox.current);
  }, [error]);

  // A new key, or a sign out: nothing read with the old one stays.
  function keyChanged() {
    setData(null);
    setRuns([]);
    setConnections([]);
    setConnectionsUnread(false);
    setRunsUnread(false);
    setSelected(null);
    setKeyNumber((n) => n + 1);
    void load();
  }

  const account = useAccount(apiKey, checkKey, answer);
  // a key held to a later month is offered none before it, and a remembered one is let go
  const reportsFrom = account.state === "ok" ? (account.reportsFrom ?? null) : null;
  useEffect(() => {
    if (month && !mayReadMonth(reportsFrom, month)) setMonth(null);
  }, [month, reportsFrom]);
  const keyFloor = reportsFrom ? `${reportsFrom}-01` : null;

  const t = data ? totals(data.points) : {};
  const nameOf = (c: Connection) => c.display_name ?? c.external_account;
  // a disconnected store stays in the list for its saved figures, and is not synced
  const connected = connections.filter((c) => c.status !== "revoked");
  // true when what is shown comes only from a connection that is no longer read
  const off = selected ? connections.some((c) => c.id === selected && c.status === "revoked") : connections.length > 0 && connected.length === 0;
  // every store disconnected beside another account that is still read: no new sales, whatever that account's last sync says
  const stores = connections.filter((c) => SALES_PLATFORMS.includes(c.platform));
  const storesOff = !selected && !off && stores.length > 0 && stores.every((c) => c.status === "revoked");
  const storesGone = `${stores.length > 1 ? "Every store is" : "The store is"} disconnected`;
  // disconnected accounts that hold no sales, whose saved figures are still among those shown
  const othersOff = selected || off ? [] : connections.filter((c) => c.status === "revoked" && !SALES_PLATFORMS.includes(c.platform));
  const syncTargets = connected.filter((c) => !selected || c.id === selected).map((c) => ({ id: c.id, name: nameOf(c) }));
  const storeNames = new Map(connections.map((c) => [c.id, nameOf(c)]));
  const rows = data ? sortDays(byDay(data.points), sort) : [];
  const today = data?.today ?? null;
  const all = data ? [...(data.earlier_points ?? []), ...data.points] : [];
  const began = data?.history_from ?? null;
  // ads can reach further back than the store, so a change is worked out only over days the store has
  const comparedFrom = data?.store_from ?? began;
  // the first day the key sees is not the first day stored, and is not said to be
  // with more than one store, a sentence about one of them says which
  const lateStores = data?.store_from_names ?? [];
  const storeFigures = lateStores.length ? `The figures of ${listWords(lateStores)}` : "The store's figures";
  const beginsText = comparedFrom ? (comparedFrom === keyFloor ? `This key's figures start on ${dayWords(comparedFrom)}.` : comparedFrom === began ? `The stored figures begin on ${dayWords(comparedFrom)}.` : `${storeFigures} begin on ${dayWords(comparedFrom)}.`) : "";
  const readTo = data?.read_to && today && data.read_to < today ? data.read_to : null;
  // a disconnected store whose sales stop inside one of the two periods is in one and not the other, so no change is worked out across it
  const gone = data?.disconnected?.length ? data.disconnected : null;
  const byMonth = data && today && month && !gone ? compareMonth(data.points, data.earlier_points ?? [], month, today, comparedFrom, readTo) : null;
  const byDays = data && today && !month && !gone ? compare(all, today, data.window_days, comparedFrom, readTo) : null;
  const moved = month ? byMonth : byDays;
  const stopped = data?.read_to_names ?? [];
  const unread = !readTo ? "" : stopped.length ? ` ${listWords(stopped)} ${stopped.length === 1 ? "has" : "have"} not been read in full from ${dayWords(readTo)} on.` : ` Nothing from ${dayWords(readTo)} on has been read in full.`;
  // what each change is against, the days it is of when they are not all of those on the card, and the sentence under the cards
  let against: number | string = data?.window_days ?? 0;
  let compared = `the last ${data?.window_days} full days`;
  let note = `Each change compares the last ${data?.window_days} full days with the ${data?.window_days} before them. Today is left out.`;
  let missing = `Not enough history to compare ${data?.window_days} days with the ${data?.window_days} before them.`;
  if (month) {
    const earlier = monthBefore(month);
    const before = monthName(earlier);
    const through = byMonth?.through ?? null;
    const from = byMonth?.from ?? 1;
    compared = through === null ? monthName(month) : spanWords(month, from, through);
    against = through === null ? before : spanWords(earlier, from, through);
    note = through === null ? `Each change compares ${monthName(month)} with ${before}.` : `Each change compares ${compared} with ${against}.`;
    if (from > 1 && comparedFrom) note += ` ${beginsText}`;
    if (readTo?.startsWith(month)) note += unread;
    else if (today?.startsWith(month)) note += " Today is left out.";
    missing = `Not enough history to compare ${monthName(month)} with ${before}.`;
    if (readTo && readTo <= `${month}-01`) missing = `There is no change to show for ${monthName(month)}.${unread}`;
    // on its 1st a month holds today alone, which no change counts: the month before may be stored whole
    else if (today === `${month}-01`) missing = `${monthName(month)} has no full day yet, so there is no change to show against ${before}. Today is left out.`;
    // one store begins too late for the month before: the reason the portal and the PDF give
    if (comparedFrom && comparedFrom !== began && (comparedFrom.startsWith(month) || firstDayStored(earlier, comparedFrom) > HALF_A_MONTH))
      missing = `No change is shown for ${monthName(month)}: ${lateStores.length ? `${listWords(lateStores)} ${lateStores.length === 1 ? "was" : "were"}` : "an account reporting these figures was"} not read for all of ${before}.`;
    if (comparedFrom && (comparedFrom.startsWith(month) || firstDayStored(earlier, comparedFrom) > 1)) missing += ` ${beginsText}`;
    if (month === reportsFrom && comparedFrom === keyFloor && keyFloor) missing = `There is no change to show against ${before}: this key's figures start on ${dayWords(keyFloor)}.`;
  } else if (comparedFrom && comparedFrom !== began) {
    missing += ` ${beginsText}`;
  }
  if (!month && readTo && data && today) {
    if (byDays?.through) {
      const first = shiftDay(today, -data.window_days);
      compared = rangeWords(first, byDays.through);
      against = rangeWords(shiftDay(first, -data.window_days), shiftDay(byDays.through, -data.window_days));
      note = `Each change compares ${compared} with ${against}, the same days ${data.window_days} days earlier.${unread}`;
    } else if (!byDays && readTo < shiftDay(today, -Math.floor(data.window_days / 2))) {
      missing = `There is no change to show.${unread}`;
    }
  }
  if (gone) missing = "There is no change to show: the two periods do not hold the same stores.";
  // the month the figures begin in holds only part of itself
  const partFrom = month ? firstDayStored(month, began) : 1;
  const part = month && today && partFrom > 1 ? spanWords(month, partFrom, today.startsWith(month) ? Number(today.slice(8)) : daysIn(month)) : null;
  // a window that reaches back further than the figures do holds only part of its days
  const shortFrom = !month && data && today && began && began > shiftDay(today, 1 - data.window_days) ? began : null;
  // a month that ends before anything is stored
  const tooEarly = Boolean(month && began && `${month}-31` < began);
  const reach = month ? syncReach(month, today) : null;
  // what a sync would still bring in before the first day stored: the store's oldest days are out of reach, so the line says where it starts
  const reachFrom = today ? shiftDay(today, 1 - SYNC_MAX_DAYS) : null;
  const syncLine = (storedFrom: string) =>
    !month || !reachFrom || reachFrom >= storedFrom || !mayWrite(account)
      ? ""
      : reachFrom <= `${month}-01`
        ? " Sync now reads any earlier days the store still gives."
        : ` Sync now reads this month from ${dayWords(reachFrom)}, the furthest back it reaches.`;
  // a platform connected later than the store: its figures in this month start part way through, with none before
  const platformFigures = new Set(data ? otherPoints(data.points, data.catalog).map((p) => p.metric_key) : []);
  const lateFigures = month && data && !part ? (data.late ?? []).filter((f) => platformFigures.has(f.metric_key)) : [];
  // the chart's days are the period's own, with the matching earlier day behind each: one window back, or the same day of the month before
  const chartDays = data && today ? (month ? monthDays(month, today) : Array.from({ length: data.window_days }, (_, i) => shiftDay(today, i - data.window_days + 1))) : [];
  const figures = new Map(byDay(all).map((r) => [r.day, r.values]));
  const earlierDay = (day: string) => (month ? `${monthBefore(month)}${day.slice(7)}` : shiftDay(day, -(data?.window_days ?? 0)));
  const series = (from: typeof figures, metric: string, earlier = false) => chartDays.map((day) => from.get(earlier ? earlierDay(day) : day)?.[metric]?.value_numeric);
  // one chart for orders, and one of sales for each currency, since two currencies share no scale
  const charts = METRICS.filter((m) => m.key === "gross_sales" || m.key === "orders").flatMap((m) => {
    const held = m.kind === "money" ? heldCurrencies((data?.points ?? []).filter((p) => p.metric_key === m.key)) : [];
    if (held.length === 0) return [{ metric: m, currency: null as string | null, title: m.label, from: figures }];
    return held.map((currency) => ({
      metric: m,
      currency: currency as string | null,
      title: held.length > 1 ? `${m.label} (${currency})` : m.label,
      from: new Map(byDay(all.filter((p) => p.metric_key === m.key && p.currency === currency)).map((r) => [r.day, r.values])),
    }));
  });
  const behind = chartDays.some((day) => figures.has(earlierDay(day)));
  // the days that would be drawn behind are before the first this key sees: whether they are stored is not for this page to say
  const heldBack = !behind && !!keyFloor && comparedFrom === keyFloor && chartDays.length > 0 && earlierDay(chartDays[0]) < keyFloor;
  const shown = (kind: "money" | "count", value: number, currency: string | null) => (kind === "money" ? formatMoney(value, currency) : formatCount(value));
  const slug = (account.state === "ok" && account.slug ? `${account.slug}-` : "") + connectionSlug(connections, selected);
  // a file is named for the days it holds: a window or a month that starts later than asked says from when
  const span = fileSpan(month, days, partFrom, shortFrom);
  const failed = runs.filter((r) => r.status === "failed");
  const shownRuns = failedOnly && failed.length > 0 ? failed : runs;
  const sortBy = (key: string) => setSort((s) => ({ key, descending: s.key === key ? !s.descending : true }));
  const columns = [{ key: "day", label: "Day" }, ...METRICS];
  // a connection that stores none of the sales figures shows its own, without five empty cards over them
  const others = data ? otherPoints(data.points, data.catalog) : [];
  const onlyOthers = others.length > 0 && !hasCore(data?.points ?? []);
  // the sentence about what each change compares needs a card that shows one
  const changed = !!moved && METRICS.some((m) => (moved.current[m.key]?.value ?? null) !== null && (moved.previous[m.key]?.value ?? null) !== null);

  return (
    <main>
      <header className="top">
        <div>
          <h1>Analytics</h1>
          {/* Staleness stated up front. The numbers are as old as the last sync
              and pretending otherwise is the failure this design prevents. */}
          <p className="sub">
            Orders and sales as stored.
            {data && off ? " Disconnected, so nothing new is read." : ""}
            {data && storesOff ? ` ${storesGone}, so no new orders or sales are read.` : ""}
            {!data
              ? ""
              : !data.last_synced_at
                ? off || storesOff ? "" : " Not synced yet."
                : storesOff
                  ? ` Other accounts: ${connected.length > 1 ? "oldest " : ""}last sync ${relativeAge(data.last_synced_at)}.`
                  : ` ${!selected && connected.length > 1 ? "Oldest last sync" : "Last sync"} ${relativeAge(data.last_synced_at)}.`}
          </p>
        </div>
        <div className="controls">
          <SiteNav here="/" />
          {/* signed out these do nothing, and stood between the keyboard and the key box */}
          {apiKey ? (
            <>
              <label className="field">
                <span>Connection</span>
                <select
                  value={selected ?? ""}
                  onChange={(e) => setSelected(e.target.value || null)}
                >
                  <option value="">All connections</option>
                  {/* The chosen one stays chosen when its name cannot be read, so the box never says "All" over one store's figures. */}
                  {selected && !connections.some((c) => c.id === selected) ? <option value={selected}>One connection (name not loaded)</option> : null}
                  {connections.map((c) => (
                    <option key={c.id} value={c.id}>
                      {nameOf(c)} ({PLATFORM_NAMES[c.platform] ?? c.platform}{c.status === "revoked" ? ", disconnected" : ""})
                    </option>
                  ))}
                </select>
              </label>
              {/* stays while it is asked again, so the keyboard on Try again is not thrown to the top of the page */}
              {connectionsUnread && signedIn ? (
                <span className="bad small">
                  The connection list could not be loaded.{" "}
                  <button type="button" className="linkish" onClick={() => void load(true)}>
                    Try again
                  </button>
                </span>
              ) : null}
              <WindowPicker
                value={month ? 0 : days}
                options={WINDOWS}
                onChange={(next) => {
                  setMonth(null);
                  setDays(next);
                }}
                disabled={waiting}
              />
              <label className="field">
                <span>Month</span>
                <select value={month ?? ""} onChange={(e) => setMonth(e.target.value || null)}>
                  <option value="">Last days</option>
                  {ready
                    ? // a kept month that has aged out of the twelve stays listed, so the box never names another period
                      [...lastMonths(new Date()), ...(month && !lastMonths(new Date()).includes(month) ? [month] : [])].filter((m) => mayReadMonth(reportsFrom, m)).map((m) => (
                        <option key={m} value={m}>
                          {monthName(m)}
                        </option>
                      ))
                    : null}
                </select>
              </label>
            </>
          ) : null}
          {isViewer(account) || account.state === "refused" ? null : <SyncButton key={keyNumber} targets={syncTargets} days={reach ?? days} scope={selected ?? ""} running={runs} onFinished={() => { setSyncs((n) => n + 1); void load(); }} />}
        </div>
      </header>

      <KeyGate
        onSet={keyChanged}
        next="Pick a date range. An admin or operator key can also press Sync now."
        account={account}
        readOnly="A viewer key cannot start a sync; an admin or operator key can."
      />

      {reportsFrom ? <p className="muted small">This key sees reports from {monthName(reportsFrom)} on.</p> : null}

      <PausedSyncs connections={connections} nameOf={nameOf} mayResume={mayWrite(account)} onResumed={() => void load()} />

      {apiKey && account.state === "ok" ? <DisputesDue apiKey={apiKey} /> : null}
      {apiKey && account.state === "ok" ? <StockShort apiKey={apiKey} /> : null}
      {apiKey && account.state === "ok" ? <PostsFailed apiKey={apiKey} /> : null}
      {apiKey && account.state === "ok" ? <MailProblem apiKey={apiKey} /> : null}

      {error ? (
        <div className="error" ref={failedBox}>
          <span role="alert">{error}</span>
          <button type="button" className="linkish" onClick={() => void load(true)}>
            Try again
          </button>
        </div>
      ) : null}
      {waiting && signedIn ? <Waiting what="Loading the stored figures" /> : null}

      <section className="cards" hidden={onlyOthers}>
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
              loading={waiting && !data && signedIn}
              change={
                moved
                  ? changeText(
                      moved.current[spec.key]?.exact ?? moved.current[spec.key]?.value,
                      moved.previous[spec.key]?.exact ?? moved.previous[spec.key]?.value,
                      against,
                      // the card holds today and the change does not, so the figure the change is of is said beside it
                      cell && moved.current[spec.key]?.value !== cell.value ? { days: compared, text: shown(spec.kind, moved.current[spec.key]?.value ?? 0, cell.currency) } : undefined,
                    )
                  : undefined
              }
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
      {data && today && rows.length > 0 && !onlyOthers && (!moved || changed) ? <p className="muted small">{moved ? note : missing}</p> : null}
      {data && rows.length > 0 && data.unread_stores?.length ? <p className="notice small">{neverReadWords(data.unread_stores)}</p> : null}
      {data && rows.length > 0 && data.disconnected?.length ? (
        <p className="muted small">{data.disconnected.map((s) => `${s.label} is disconnected, so its sales are here to ${dayWords(s.last)} only.`).join(" ")}</p>
      ) : null}
      {data && shortFrom && rows.length > 0 ? (
        <p className="muted small">
          The {data.window_days} days shown hold figures from {dayWords(shortFrom)} on only, {shortFrom === keyFloor ? "the first day this key sees" : "when the stored figures begin"}.
        </p>
      ) : null}
      {part && month && began && rows.length > 0 ? (
        <p className="muted small">
          {monthName(month)} holds {part} only: the stored figures begin on {dayWords(began)}.
          {syncLine(began)}
        </p>
      ) : null}
      {month && lateFigures.length > 0 && rows.length > 0 ? (
        <p className="muted small">
          {/* one sentence for each day accounts begin on, not one for each figure they feed: the words of the monthly report */}
          {lateWords(lateFigures)}
          {syncLine(lateFigures.map((f) => f.first).sort().at(-1)!)}
        </p>
      ) : null}

      {data && today && rows.length > 0 && !onlyOthers && charts.length > 0 ? (
        <section aria-labelledby="trend">
          <h2 id="trend">Trend</h2>
          <div className="trends">
            {charts.map(({ metric, currency, title, from }) => (
              <TrendChart
                key={title}
                title={title}
                days={chartDays}
                values={series(from, metric.key)}
                // bars for a store the later days do not hold would draw the fall the sentence above does not claim
                before={gone ? [] : series(from, metric.key, true)}
                format={(v) => (metric.kind === "money" ? formatMoney(v, currency) : formatCount(v))}
                today={today}
              />
            ))}
          </div>
          <p className="muted small">
            {gone
              ? "No earlier days are drawn behind these, since the two periods do not hold the same stores."
              : behind
                ? "The pale bars are the same days one period earlier."
                : heldBack
                  ? `This key's figures start on ${dayWords(keyFloor!)}, so no earlier days are drawn behind these.`
                  : "No earlier figures are stored to show behind these."}
            {chartDays.includes(today) ? " Today's bar is an outline, since the day is not over." : ""}
          </p>
        </section>
      ) : null}

      {others.length > 0 && othersOff.length > 0 && connected.length > 0 ? (
        <p className="muted small">
          {othersOff.map(nameOf).join(", ")} {othersOff.length === 1 ? "is" : "are"} disconnected, so nothing new is read from {othersOff.length === 1 ? "it" : "them"}.
        </p>
      ) : null}
      {others.length > 0 && data?.catalog ? <OtherFigures points={others} catalog={data.catalog} today={today ?? undefined} readTo={readTo} download={mayDownload(account)} fileName={`analytics-${slug}platforms-${span}.csv`} /> : null}

      {apiKey ? <SearchPanel key={`search-${keyNumber}`} synced={syncs} /> : null}

      <section hidden={onlyOthers}>
        <h2>By day</h2>
        {!signedIn ? (
          <p className="empty">Your orders and sales for each day show here once you add your key above.</p>
        ) : waiting && !data ? (
          <p className="empty">Loading.</p>
        ) : !data ? (
          <p className="empty">The daily figures could not be loaded.</p>
        ) : rows.length === 0 ? (
          <div className="empty">
            {tooEarly && month && began ? (
              <p>
                The stored figures begin on {dayWords(began)}, so there is nothing for {monthName(month)}.
              </p>
            ) : (
              <p>
                No stored data for {month ? monthName(month) : "this window"}.{" "}
                {connections.find((c) => c.id === selected)?.status === "revoked"
                  ? "This connection is disconnected, so nothing new is read for it: widen the range or pick an earlier month to see its saved figures."
                  : storesOff
                    ? `${storesGone}, so no new orders or sales are read: widen the range or pick an earlier month to see the saved figures.`
                    : isViewer(account)
                      ? "Ask your agency when the figures will be there, or widen the range."
                      : "Run a sync, or widen the range."}
              </p>
            )}
            {connections.length === 0 && !connectionsUnread ? (
              account.state === "ok" && account.role === "admin" ? (
                <p>
                  No store is connected to this account yet. <Link href="/access">Connect a store</Link>
                </p>
              ) : (
                <p>No store is connected to this account yet, so an admin connects one first.</p>
              )
            ) : null}
            {tooEarly && began ? (
              <button type="button" className="primary" onClick={() => setMonth(began.slice(0, 7))}>
                Show {monthName(began.slice(0, 7))}
              </button>
            ) : days < 90 || month ? (
              <button
                type="button"
                className="primary"
                onClick={() => {
                  setMonth(null);
                  setDays(90);
                }}
              >
                Show 90 days
              </button>
            ) : null}
          </div>
        ) : (
          <>
            <p className="table-tools">
              <span className="muted">Press a column name to sort.</span>
              {mayDownload(account) ? (
                <button type="button" className="linkish" onClick={() => {
                  const name = `analytics-${slug}by-day-${span}.csv`;
                  saveText(daysCsv(rows, today ?? undefined, data.points, readTo), name, "text/csv; charset=utf-8");
                  announce(`Saved ${name}`);
                }}>
                  Download CSV
                </button>
              ) : null}
            </p>
            <WideTable label="Daily figures, scrollable" wrap="table-wrap days">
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
                      <th scope="row">
                        {row.day}
                        {row.day === today ? <span className="muted so-far"> today, so far</span> : null}
                        {dayNote(row.day, today ?? undefined, readTo) === "not read in full" ? <span className="muted so-far"> not read in full</span> : null}
                      </th>
                      {METRICS.map((m) => {
                        const p = row.values[m.key];
                        if (!p) {
                          const split = m.kind === "money" ? moneyByCurrency(data?.points ?? [], row.day, m.key) : [];
                          return split.length > 1 ? (
                            <td key={m.key}>
                              {split.map((s) => (
                                <div key={s.currency}>{formatMoney(s.value, s.currency)}</div>
                              ))}
                            </td>
                          ) : (
                            <td key={m.key} className="muted">-</td>
                          );
                        }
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
            </WideTable>
          </>
        )}
      </section>

      {apiKey ? <DeliveriesPanel key={`deliveries-${keyNumber}`} /> : null}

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
        {!signedIn ? <p className="empty">Your sync log appears once you add your key.</p> : null}
        {signedIn && runsUnread ? (
          <p className="table-tools">
            <button type="button" className="linkish" aria-label="Try again to load the sync log" onClick={() => void load(true)}>
              Try again
            </button>
          </p>
        ) : null}
        <WideTable label="Sync log, scrollable" hidden={!signedIn}>
          <table>
            <thead>
              <tr>
                <th>Started (UTC)</th>
                <th>Connection</th>
                <th>Started by</th>
                <th>Status</th>
                <th>Rows saved</th>
                <th>Requests</th>
                <th>Rate limit waits</th>
                <th>Error</th>
              </tr>
            </thead>
            <tbody>
              {shownRuns.length === 0 ? (
                <tr>
                  <td colSpan={8} className="muted">
                    {waiting && signedIn ? "Loading." : error || runsUnread ? "The sync log could not be loaded." : "No syncs recorded yet."}
                  </td>
                </tr>
              ) : (
                shownRuns.map((r) => (
                  <tr key={r.id}>
                    <th scope="row">{r.started_at?.replace("T", " ").slice(0, 16) ?? "-"}</th>
                    <td>{storeNames.get(r.connection_id) ?? "-"}</td>
                    <td>{r.trigger}</td>
                    <td className={r.status === "failed" ? "bad" : ""}>{r.status}</td>
                    <td>{r.rows_written}</td>
                    <td>{r.api_calls}</td>
                    <td>{r.throttle_waits}</td>
                    <td className="muted wrap">{runProblem(r)}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </WideTable>
      </section>
    </main>
  );
}