"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { addPromoAction, createOrderAction, downloadWorkbookAction, exportPurchaseOrdersAction, loadPlanAction, removePromoAction } from "@/app/inventory/actions";
import { KeyGate } from "@/components/KeyGate";
import { KpiCard } from "@/components/KpiCard";
import { PurchaseOrders } from "@/components/PurchaseOrders";
import { Waiting } from "@/components/Waiting";
import { FILTERS, LABEL_TEXT, SHORTAGE_TEXT, STATUS_TEXT, basisText, coverText, inboundText, matchesFilter, trendText, velocityText, type LabelFilter } from "@/lib/inventory/format";
import { promoFormSchema, workbookRequestSchema, type PoFormat } from "@/lib/inventory/input";
import type { LineView, PlanView } from "@/lib/inventory/view";
import { plural, withFix } from "@/lib/messages";
import { keep, recall } from "@/lib/remember";
import type { ExportActionResult } from "@/lib/report/action-types";
import { saveFile } from "@/lib/report/download";

function storedKey(): string | undefined {
  try {
    return window.localStorage.getItem("apiKey") || undefined;
  } catch {
    return undefined;
  }
}

const VIEW = "inventory-view";
const NO_ANSWER = "Could not reach the server. Try again.";

type View = { filter: LabelFilter; query: string };

function isView(v: unknown): v is View {
  const x = v as View;
  return typeof x === "object" && x !== null && typeof x.query === "string" && FILTERS.some((f) => f.value === x.filter);
}

/** True when the words typed are in the variant's name or SKU. */
function found(line: LineView, query: string): boolean {
  const words = query.trim().toLowerCase();
  return words === "" || `${line.name} ${line.sku ?? ""}`.toLowerCase().includes(words);
}

/** The key bar, the exceptions, the planning table, the purchase order drafts and the promotion form, all over the stored plan. */
export function InventoryPanel() {
  const [key, setKey] = useState<string | undefined>(undefined);
  const [plan, setPlan] = useState<PlanView | undefined>(undefined);
  const [error, setError] = useState<string | undefined>(undefined);
  const [notice, setNotice] = useState<string | undefined>(undefined);
  const [loading, setLoading] = useState(false);
  const [view, setView] = useState({ filter: "all", query: "" } as View);
  const [ready, setReady] = useState(false);
  const [ordersToken, setOrdersToken] = useState(0);
  const [noPlan, setNoPlan] = useState(false);
  // What the Undo button beside the notice takes back, while there is something to take back.
  const [undo, setUndo] = useState({} as { run?: () => Promise<void> });
  const [working, setWorking] = useState("");
  // Which download is current. A stopped one that answers late saves nothing.
  const job = useRef(0);
  const { filter, query } = view;

  const say = useCallback((message: string | undefined, takeBack?: () => Promise<void>) => {
    setNotice(message);
    setUndo({ run: takeBack });
  }, []);

  function show(next: View) {
    setView(next);
    keep(VIEW, next);
  }

  const load = useCallback(async (apiKey: string | undefined) => {
    setError(undefined);
    setNoPlan(false);
    if (!apiKey) {
      setPlan(undefined);
      return;
    }
    setLoading(true);
    try {
      const result = await loadPlanAction({ apiKey });
      if (result.ok) setPlan(result.plan);
      else {
        setPlan(undefined);
        if (result.code === "no_plan") setNoPlan(true);
        else setError(result.message);
      }
    } catch {
      setError(NO_ANSWER);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    const k = storedKey();
    const kept = recall(VIEW, isView);
    if (kept) setView(kept);
    setKey(k);
    setReady(true);
    void load(k);
  }, [load]);

  function onKey(next: string | undefined) {
    setKey(next);
    say(undefined);
    void load(next);
  }

  /** Read everything again with the same key: the retry after a failure. */
  function again() {
    setOrdersToken((n) => n + 1);
    void load(key);
  }

  /** A file made by the server: say what is being made, let it be stopped, save it when it arrives. */
  async function fetchFile(what: string, make: () => Promise<ExportActionResult>) {
    setError(undefined);
    say(undefined);
    const mine = ++job.current;
    setWorking(what);
    try {
      const result = await make();
      if (mine !== job.current) return;
      if (!result.ok) {
        setError(result.message);
        return;
      }
      saveFile(result.base64, result.filename, result.mimeType);
      say(`Saved ${result.filename}`);
    } catch {
      if (mine === job.current) setError(NO_ANSWER);
    } finally {
      if (mine === job.current) setWorking("");
    }
  }

  function stopFile() {
    job.current++;
    setWorking("");
    say("Stopped. No file was saved.");
  }

  async function download(format: PoFormat, supplier?: string) {
    if (!key) return;
    await fetchFile("Making the file", () => exportPurchaseOrdersAction({ apiKey: key, format, ...(supplier ? { supplier } : {}) }));
  }

  async function createOrder(supplier: string) {
    if (!key) return;
    setError(undefined);
    say(undefined);
    try {
      const result = await createOrderAction({ apiKey: key, supplier });
      if (!result.ok) {
        setError(result.message);
        return;
      }
      setOrdersToken((n) => n + 1);
      say(`Draft order made for ${supplier}. Place it below when it is sent.`);
    } catch {
      setError(NO_ANSWER);
    }
  }

  async function downloadWorkbook(settings: { promoFactor?: number; promoFrom?: string; promoTo?: string }) {
    if (!key) return;
    await fetchFile("Making the workbook", () => downloadWorkbookAction({ apiKey: key, ...settings }));
  }

  /** A promotion was saved: offer to take it back, and read the plan again. */
  async function promoSaved(promoId: string) {
    const apiKey = key;
    if (!apiKey) return;
    say("Promotion saved. The next plan uses it.", async () => {
      setError(undefined);
      try {
        const result = await removePromoAction({ apiKey, promoId });
        if (!result.ok) {
          setError(result.message);
          return;
        }
        say("Promotion removed.");
        await load(apiKey);
      } catch {
        setError(NO_ANSWER);
      }
    });
    await load(apiKey);
  }

  const lines = plan ? plan.lines.filter((l) => matchesFilter(l, filter) && found(l, query)) : [];
  const shortages = plan ? plan.lines.filter((l) => l.shortage) : [];

  return (
    <>
      <KeyGate onSet={(k) => onKey(k ?? undefined)} next="Read the exceptions first, then make orders from the drafts." />

      {/* stays at the top of the window while the page scrolls, so the answer to a button far down is still seen */}
      <div className="answers">
        {error ? (
          <div className="error">
            <span role="alert">{withFix(error)}</span>
            <button type="button" className="linkish" onClick={again}>
              Try again
            </button>
          </div>
        ) : undefined}
        {notice ? (
          <div className="ok-note">
            <span role="status">{notice}</span>
            {undo.run ? (
              <button type="button" className="linkish" onClick={() => void undo.run?.()}>
                Undo
              </button>
            ) : null}
          </div>
        ) : undefined}
        {working ? <Waiting what={working} onStop={stopFile} /> : undefined}
      </div>
      {loading && !plan ? <Waiting what="Loading the stored plan" /> : undefined}
      {noPlan ? (
        <div className="empty">
          <p>No inventory plan is stored yet. Run a sync, then the plan.</p>
          <button type="button" className="primary" onClick={again}>
            Check again
          </button>
        </div>
      ) : undefined}

      {plan ? (
        <>
          <p className="sub" data-testid="plan-date">
            Plan for {plan.asOf}, {plan.tenantName}. {plural(plan.alerts.length, "alert")} raised so far.
          </p>
          <section className="cards" aria-label="Summary">
            <KpiCard label="Variants" value={String(plan.summary.variants)} />
            <KpiCard label="Shortages" value={String(plan.summary.shortages)} hint="short on cover or out of stock" />
            <KpiCard label="To reorder" value={String(plan.summary.toReorder)} />
            <KpiCard label="Best sellers" value={String(plan.summary.bestSellers)} />
            <KpiCard label="Rising" value={String(plan.summary.rising)} />
            <KpiCard label="Slow movers" value={String(plan.summary.slowMovers)} />
          </section>

          <section className="inv-section" aria-labelledby="exceptions">
            <h2 id="exceptions">Exceptions</h2>
            {shortages.length === 0 ? (
              <p className="empty">Nothing is short against its lead time.</p>
            ) : (
              <div className="table-wrap" tabIndex={0} role="region" aria-label="Short variants, scrollable">
                <table>
                  <thead>
                    <tr>
                      <th>Variant</th>
                      <th>Problem</th>
                      <th>Cover (days)</th>
                      <th>Lead time</th>
                      <th>Runs out</th>
                      <th>Suggested order</th>
                      <th>Supplier</th>
                    </tr>
                  </thead>
                  <tbody>
                    {shortages.map((l) => (
                      <tr key={l.variantId}>
                        <td>{l.name}</td>
                        <td>
                          <span className="inv-tag short">{l.shortage ? SHORTAGE_TEXT[l.shortage] : ""}</span>
                        </td>
                        <td>{coverText(l.coverDays)}</td>
                        <td>{l.leadTimeDays === null ? "-" : `${l.leadTimeDays} days`}</td>
                        <td>{l.stockoutDate ?? "-"}</td>
                        <td>{l.suggestedQty > 0 ? l.suggestedQty : "-"}</td>
                        <td>{l.supplier ?? "-"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="inv-section" aria-labelledby="orders">
            <h2 id="orders">Purchase order drafts</h2>
            {plan.orders.length === 0 ? (
              <p className="empty">Nothing needs ordering from a supplier.</p>
            ) : (
              <>
                <div className="inv-orders">
                  {plan.orders.map((o) => (
                    <div className="inv-order" key={o.supplier} data-testid={`po-${o.supplier}`}>
                      <h3>{o.supplier}</h3>
                      <div className="muted">
                        Lead time {o.leadTimeDays} days, expected {o.expectedOn}
                        {o.total ? `, ${o.total}` : ""}
                      </div>
                      <ul>
                        {o.lines.map((l) => (
                          <li key={l.sku + l.description}>
                            {l.quantity} x {l.description}
                            {l.sku ? ` (${l.sku})` : ""}
                          </li>
                        ))}
                      </ul>
                      {o.linesWithoutCost > 0 ? <p className="inv-note">{plural(o.linesWithoutCost, "line")} without a unit cost, left out of the total.</p> : undefined}
                      <div className="inv-actions">
                        <button type="button" disabled={!ready} onClick={() => void createOrder(o.supplier)}>
                          Create order for {o.supplier}
                        </button>
                        <button type="button" disabled={!ready} onClick={() => void download("csv", o.supplier)}>
                          CSV for {o.supplier}
                        </button>
                        <button type="button" disabled={!ready} onClick={() => void download("xlsx", o.supplier)}>
                          Excel for {o.supplier}
                        </button>
                        <button type="button" disabled={!ready} onClick={() => void download("sheets", o.supplier)}>
                          Sheets paste for {o.supplier}
                        </button>
                      </div>
                    </div>
                  ))}
                </div>
                <div className="inv-actions">
                  <button type="button" disabled={!ready} onClick={() => void download("csv")}>
                    All suppliers, CSV
                  </button>
                  <button type="button" disabled={!ready} onClick={() => void download("xlsx")}>
                    All suppliers, Excel
                  </button>
                  <button type="button" disabled={!ready} onClick={() => void download("sheets")}>
                    All suppliers, Sheets paste
                  </button>
                </div>
                <p className="inv-note">A draft is for you to approve and send.</p>
              </>
            )}
          </section>

          <PurchaseOrders apiKey={key} ready={ready} reloadToken={ordersToken} setError={setError} setNotice={say} />

          <WorkbookForm ready={ready} onDownload={downloadWorkbook} setError={setError} />

          <section className="inv-section" aria-labelledby="planning">
            <h2 id="planning">Planning table</h2>
            <div className="inv-toolbar">
              <label className="field">
                <span>Show</span>
                <select aria-label="Show" value={filter} onChange={(e) => show({ filter: e.target.value as LabelFilter, query })}>
                  {FILTERS.map((f) => (
                    <option key={f.value} value={f.value}>
                      {f.text}
                    </option>
                  ))}
                </select>
              </label>
              <label className="field">
                <span>Find</span>
                <input type="search" value={query} placeholder="name or SKU" maxLength={80} onChange={(e) => show({ filter, query: e.target.value })} />
              </label>
              <span className="muted">
                {lines.length} of {plan.lines.length} variants
              </span>
            </div>
            {lines.length === 0 && plan.lines.length > 0 ? (
              <p className="empty">
                No variant matches.{" "}
                <button type="button" className="linkish" onClick={() => show({ filter: "all", query: "" })}>
                  Show everything
                </button>
              </p>
            ) : undefined}
            <div className="table-wrap" tabIndex={0} role="region" aria-label="All variants, scrollable">
              <table>
                <thead>
                  <tr>
                    <th>Variant</th>
                    <th>Class</th>
                    <th>Label</th>
                    <th>On hand</th>
                    <th>Sold per day</th>
                    <th>Trend</th>
                    <th>Cover (days)</th>
                    <th>Lead time</th>
                    <th>Safety stock</th>
                    <th>Reorder point</th>
                    <th>Order</th>
                    <th>Revenue</th>
                  </tr>
                </thead>
                <tbody>
                  {lines.map((l) => (
                    <tr key={l.variantId}>
                      <td>
                        {l.name}
                        {l.sku ? <span className="muted"> {l.sku}</span> : undefined}
                        {STATUS_TEXT[l.status] ? <div className="muted">{STATUS_TEXT[l.status]}</div> : undefined}
                      </td>
                      <td>{l.abcClass}</td>
                      <td>
                        <span className={`inv-tag ${l.label}`}>{LABEL_TEXT[l.label]}</span>
                      </td>
                      <td>
                        {l.available}
                        {l.incoming > 0 ? <span className="muted"> {inboundText(l)}</span> : undefined}
                        {l.inboundLate ? <span className="inv-tag short"> Late</span> : undefined}
                      </td>
                      <td title={basisText(l.countedDays, l.windowDays, l.outDays, l.unknownDays)}>{velocityText(l.velocity)}</td>
                      <td>{trendText(l.trendRatio, l.label)}</td>
                      <td className={l.shortage ? "bad" : undefined}>
                        {coverText(l.coverDays)}
                        {/* a word beside the colour */}
                        {l.shortage ? " short" : ""}
                      </td>
                      <td>{l.leadTimeDays === null ? "-" : `${l.leadTimeDays}`}</td>
                      <td>{l.safetyStock ?? "-"}</td>
                      <td>{l.reorderPoint ?? "-"}</td>
                      <td>{l.suggestedQty > 0 ? l.suggestedQty : "-"}</td>
                      <td>{l.revenue}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="inv-note">Sold per day counts only days on sale. Hover it for the days used.</p>
          </section>

          <PromoForm apiKey={key} ready={ready} onSaved={promoSaved} setError={setError} setNotice={say} />
        </>
      ) : undefined}
    </>
  );
}

type PromoProps = {
  apiKey: string | undefined;
  ready: boolean;
  onSaved: (promoId: string) => Promise<void>;
  setError: (message: string | undefined) => void;
  setNotice: (message: string | undefined) => void;
};

/** A dated promotion factor, entered by a person; the next plan run multiplies the forecast by it. */
function PromoForm({ apiKey, ready, onSaved, setError, setNotice }: PromoProps) {
  const [sku, setSku] = useState("");
  const [startsOn, setStartsOn] = useState("");
  const [endsOn, setEndsOn] = useState("");
  const [factor, setFactor] = useState("1.5");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setError(undefined);
    setNotice(undefined);
    const draft = { sku: sku || undefined, startsOn, endsOn, factor: Number(factor), note: note || undefined };
    const checked = promoFormSchema.safeParse(draft);
    if (!checked.success) {
      setError(checked.error.issues[0]?.message ?? "Check the promotion.");
      return;
    }
    if (!apiKey) {
      setError("Add your key above first.");
      return;
    }
    setBusy(true);
    try {
      const result = await addPromoAction({ ...checked.data, apiKey });
      if (!result.ok) {
        setError(result.message);
        return;
      }
      await onSaved(result.promoId);
    } catch {
      setError("Could not reach the server. Try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="inv-section" aria-labelledby="promo">
      <h2 id="promo">Promotion</h2>
      <p className="sub">A factor of 1.5 means half as much again. Leave the SKU empty for all variants.</p>
      <p className="inv-note">The factor is above 0 and at most 20. A promotion runs for at most a year.</p>
      <form className="inv-form" onSubmit={(e) => void submit(e)} noValidate>
        <label>
          SKU
          <input value={sku} maxLength={80} onChange={(e) => setSku(e.target.value)} placeholder="all variants" />
        </label>
        <label>
          From
          <input type="date" value={startsOn} onChange={(e) => setStartsOn(e.target.value)} />
        </label>
        <label>
          To
          <input type="date" value={endsOn} onChange={(e) => setEndsOn(e.target.value)} />
        </label>
        <label>
          Factor
          <input inputMode="decimal" value={factor} onChange={(e) => setFactor(e.target.value)} />
        </label>
        <label>
          Note
          <input value={note} maxLength={200} onChange={(e) => setNote(e.target.value)} />
        </label>
        <button type="submit" className="primary" disabled={!ready || busy}>
          {busy ? "Saving" : "Save promotion"}
        </button>
      </form>
    </section>
  );
}

type WorkbookProps = {
  ready: boolean;
  onDownload: (settings: { promoFactor?: number; promoFrom?: string; promoTo?: string }) => Promise<void>;
  setError: (message: string | undefined) => void;
};

/** The plan as an Excel workbook with live formulas. The promotion is optional: left empty it starts from the one entered for all variants, if any. */
function WorkbookForm({ ready, onDownload, setError }: WorkbookProps) {
  const [factor, setFactor] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setError(undefined);
    const checked = workbookRequestSchema.omit({ apiKey: true }).safeParse({
      promoFactor: factor === "" ? undefined : Number(factor),
      promoFrom: from === "" ? undefined : from,
      promoTo: to === "" ? undefined : to,
    });
    if (!checked.success) {
      setError(checked.error.issues[0]?.message ?? "Check the workbook settings.");
      return;
    }
    setBusy(true);
    try {
      await onDownload(checked.data);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="inv-section" aria-labelledby="workbook">
      <h2 id="workbook">Plan workbook</h2>
      {/* COPY-OK: two short sentences a planner needs before the button */}
      <p className="sub">Excel with live formulas you can change. Leave the promotion empty to use the one entered.</p>
      <p className="inv-note">A promotion factor is above 0 and at most 20.</p>
      <form className="inv-form" onSubmit={(e) => void submit(e)} noValidate>
        <label>
          Promotion factor
          <input inputMode="decimal" value={factor} onChange={(e) => setFactor(e.target.value)} placeholder="as entered" />
        </label>
        <label>
          Promotion from
          <input type="date" value={from} onChange={(e) => setFrom(e.target.value)} />
        </label>
        <label>
          Promotion to
          <input type="date" value={to} onChange={(e) => setTo(e.target.value)} />
        </label>
        <button type="submit" className="primary" disabled={!ready || busy}>
          {busy ? "Preparing" : "Download workbook"}
        </button>
      </form>
    </section>
  );
}
