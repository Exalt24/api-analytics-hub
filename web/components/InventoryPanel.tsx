"use client";

import { useCallback, useEffect, useRef, useState, type RefObject } from "react";
import Link from "next/link";
import { accountAction } from "@/app/account-actions";
import { addPromoAction, createOrderAction, createShortOrderAction, downloadWorkbookAction, exportOrderAction, exportPurchaseOrdersAction, loadPlanAction, recalculatePlanAction, removePromoAction } from "@/app/inventory/actions";
import { useOnePress } from "@/components/OnePress";
import { KeyGate } from "@/components/KeyGate";
import { KpiCard } from "@/components/KpiCard";
import { PurchaseOrders } from "@/components/PurchaseOrders";
import { StockSetup } from "@/components/StockSetup";
import { Waiting } from "@/components/Waiting";
import { WideTable } from "@/components/WideTable";
import { mayDownload, mayWrite, useAccount, type Account } from "@/lib/account";
import { DOWNLOADS_OFF } from "@/lib/key-limits";
import { FILTERS, LABEL_TEXT, NO_PLAN, SHORTAGE_TEXT, STATUS_TEXT, basisText, coverText, inboundText, matchesFilter, trendText, velocityText, type LabelFilter } from "@/lib/inventory/format";
import { asked as askedNow, focusOn, held, keepPlace } from "@/lib/focus";
import { draftSeen } from "@/lib/inventory/seen";
import { orderRef, promoFormSchema, workbookSettingsSchema, type PoFormat } from "@/lib/inventory/input";
import type { OrderView } from "@/lib/inventory/orders";
import type { LineView, PlanView } from "@/lib/inventory/view";
import { plural, UNFINISHED_DATE, withFix } from "@/lib/messages";
import { announce } from "@/lib/announce";
import { keep, recall } from "@/lib/remember";
import type { ExportActionResult } from "@/lib/report/action-types";
import { saveFile } from "@/lib/report/download";
import { TookTooLong, withTimeLimit } from "@/lib/time-limit";
import { recalculated } from "@/lib/inventory/notice";
import { useKept } from "@/lib/drafts";
import { useLateWrites } from "@/lib/late";

function storedKey(): string | undefined {
  try {
    return window.localStorage.getItem("apiKey") || undefined;
  } catch {
    return undefined;
  }
}

const VIEW = "inventory-view";
const NO_ANSWER = "Could not reach the server. Try again.";
const TOO_LONG = "The server took too long to answer. Try again.";

const checkKey = (apiKey: string): Promise<Account> => accountAction({ apiKey });

/** `retry` offers Try again, which reads the page's figures once more. It is off for a refusal, where that changes nothing. */
export type SetError = (message: string | undefined, retry?: boolean) => void;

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

/** What is on the way to a short variant, and whether the stock is gone before it lands. */
function OnTheWay({ line }: { line: LineView }) {
  const cancelled = line.inboundCancelled ?? 0;
  const takenBack = line.takenBackSince ?? 0;
  if (line.incoming <= 0 && line.openSince <= 0 && line.receivedSince <= 0 && cancelled <= 0 && takenBack <= 0) return "-";
  const expected = line.inboundLate ? null : line.inboundExpectedOn;
  // stock already gone, with goods coming later, is as much a gap as stock that will not last until they land; with nothing left to come there is no gap to date
  const coming = line.incoming > 0 || line.openSince > 0;
  const out = coming && line.available <= 0;
  const gap = coming && !out && line.stockoutDate !== null && expected !== null && line.stockoutDate < expected;
  return (
    <>
      {inboundText(line)}
      {cancelled > 0 ? <div>{cancelled} cancelled since the plan</div> : undefined}
      {takenBack > 0 ? <div>{takenBack} taken back since the plan, still counted as on hand</div> : undefined}
      {line.openSince > 0 ? <div>{line.receivedSince > 0 ? `+${line.openSince} still on order` : `+${line.openSince} ordered since the plan`}</div> : undefined}
      {line.receivedSince > 0 ? <div>{line.receivedSince} received since the plan</div> : undefined}
      {line.inboundLate ? <span className="inv-tag short"> Late</span> : undefined}
      {line.inboundWas ? <div className="muted">The plan had {line.inboundWas}. Recalculate it for new run-out dates.</div> : undefined}
      {out ? <div className="bad">{expected === null ? "Out of stock until it arrives" : `Out of stock until ${expected}`}</div> : undefined}
      {gap ? <div className="bad">Runs out before it arrives</div> : undefined}
    </>
  );
}

/** True when goods the plan counted on were cancelled and as many have not been ordered again. */
function shortOfCancelled(line: LineView): boolean {
  return (line.inboundCancelled ?? 0) > line.orderedSince;
}

/** True when the plan counted goods that are not coming or never came, so its quantity is too low. */
function outdated(line: LineView): boolean {
  return shortOfCancelled(line) || (line.takenBackSince ?? 0) > 0;
}

/** Whole days since the plan was made, when that is more than one. */
function planAge(asOf: string): number | undefined {
  const days = Math.floor((Date.now() - Date.parse(asOf)) / 86_400_000);
  return days > 1 ? days : undefined;
}

/** The oldest stock reading behind the plan, when it is more than a day older than the plan. */
function staleRead(lines: LineView[], asOf: string): string | undefined {
  const oldest = lines.flatMap((l) => (l.stockReadOn ? [l.stockReadOn] : [])).sort()[0];
  return oldest && Date.parse(asOf) - Date.parse(oldest) > 86_400_000 ? oldest : undefined;
}

/** The suggested order cell: the quantity, or why there is none. */
function suggestedText(line: LineView): string {
  if (outdated(line)) return line.suggestedQty > 0 ? `${line.suggestedQty}, recalculate the plan` : "Recalculate the plan";
  if (line.suggestedQty > 0) return String(line.suggestedQty);
  const short = line.slightlyShort;
  return short ? `${coveredText(line)}: ${short.by} short, smallest order ${short.smallest}` : coveredText(line);
}

/** Why nothing is suggested. */
function coveredText(line: LineView): string {
  if (line.orderedSince > 0 && line.receivedSince > 0) {
    // part of it may be in: the two amounts are said apart, as the On the way column says them
    return line.openSince > 0 ? `none, ${line.openSince} on order and ${line.receivedSince} received` : `none, ${line.receivedSince} received since the plan`;
  }
  if (line.orderedSince > 0) return `none, ${line.orderedSince} ordered since the plan`;
  if (line.incoming > 0) return `none, ${line.incoming} on the way`;
  return line.receivedSince > 0 ? `none, ${line.receivedSince} received since the plan` : "-";
}

type SortKey = "name" | "available" | "velocity" | "coverDays" | "suggestedQty" | "revenueValue";
type LineSort = { key: SortKey; descending: boolean };

/** The planning table in the order asked for. A figure that is not known goes last either way. Null is the plan's own order, shortages first. */
export function sortLines(lines: readonly LineView[], sort: LineSort | null): LineView[] {
  if (!sort) return [...lines];
  const way = sort.descending ? -1 : 1;
  return [...lines].sort((a, b) => {
    const x = a[sort.key];
    const y = b[sort.key];
    if (x === null || y === null) return x === y ? 0 : x === null ? 1 : -1;
    return way * (typeof x === "string" ? x.localeCompare(String(y)) : x - Number(y)) || a.name.localeCompare(b.name);
  });
}

function SortHead({ label, column, sort, onSort }: { label: string; column: SortKey; sort: LineSort | null; onSort: (next: LineSort) => void }) {
  const on = sort?.key === column;
  // the names and the days of cover are read from the low end first, the amounts from the high end
  const first = column !== "name" && column !== "coverDays";
  return (
    <th aria-sort={on ? (sort.descending ? "descending" : "ascending") : undefined}>
      <button type="button" className="sort" onClick={() => onSort({ key: column, descending: on ? !sort.descending : first })}>
        {label}
        <span aria-hidden="true">{on ? (sort.descending ? " ▼" : " ▲") : ""}</span>
      </button>
    </th>
  );
}

/** The bytes of a text file, which arrive as base64, back into the text. */
function textOf(base64: string): string {
  return new TextDecoder().decode(Uint8Array.from(atob(base64), (c) => c.charCodeAt(0)));
}

/** The key bar, the exceptions, the planning table, the purchase order drafts and the promotion form, all over the stored plan. */
export function InventoryPanel() {
  const [key, setKey] = useState<string | undefined>(undefined);
  const [plan, setPlan] = useState<PlanView | undefined>(undefined);
  const [error, setErrorState] = useState<{ message: string; retry: boolean } | undefined>(undefined);
  const [notice, setNotice] = useState<string | undefined>(undefined);
  const [loading, setLoading] = useState(false);
  const [view, setView] = useState({ filter: "all", query: "" } as View);
  const [ready, setReady] = useState(false);
  const [ordersToken, setOrdersToken] = useState(0);
  const [noPlan, setNoPlan] = useState(false);
  // What the Undo button beside the notice takes back, while there is something to take back.
  const [undo, setUndo] = useState({} as { run?: () => Promise<void> });
  const [working, setWorking] = useState("");
  const [sort, setSort] = useState<LineSort | null>(null);
  const [recalculating, setRecalculating] = useState(false);
  // said under the promotions while one is being removed or put back
  const [changing, setChanging] = useState("");
  // whether a plan is on the screen, for a read that fails
  const shown = useRef(false);
  // The supplier whose draft order is being made, and the suppliers that already have a draft.
  const [creating, setCreating] = useState("");
  // null until the purchase orders were read: an order is only offered once it is known which suppliers have a draft already
  // COPY-OK: code, not screen text
  const [drafts, setDrafts] = useState<ReadonlyMap<string, OrderView> | null>(null);
  // Which download is current. A stopped one that answers late saves nothing.
  const job = useRef(0);
  // Its request, which Stop gives up.
  const stopper = useRef<AbortController | null>(null);
  // Promotions being removed or put back, so that a second press of the same button sends nothing.
  const removing = useRef(new Set<string>());
  // The button that started it, which takes the focus back when the person stops it.
  const startedBy = useRef<HTMLElement | null>(null);
  // The key now in use, and the number of the newest read. An answer asked for with another key is dropped, so a sign out leaves nothing behind.
  const current = useRef<string | undefined>(undefined);
  const reading = useRef(0);
  // The supplier whose button was just replaced by its "has a draft" line, which takes the focus.
  const made = useRef("");
  // COPY-OK: code, not screen text
  const promoHeading = useRef<HTMLHeadingElement>(null);
  // the notice sits at the top of the window, far from the promotion form by the keyboard, so it is given the focus: its Undo is one Tab on
  const noticeBox = useRef<HTMLDivElement>(null);
  const toNotice = useRef(false);
  // The pinned answers, and where the person was before they stepped into them, which is where Dismiss and Tab put them back.
  const answers = useRef<HTMLDivElement>(null);
  const cameFrom = useRef<HTMLElement | null>(null);
  // the section that was in: a removed button leaves its heading to go back to
  const cameFromSection = useRef<HTMLElement | null>(null);
  // the keyboard was moved to the notice from code, so leaving it goes back to where the person was and not on from the top of the page
  const jumped = useRef(false);
  // the last place outside the answers, noted as it is reached: a button that is gone by the time its notice shows still says which section it was in
  useEffect(() => {
    const note = (event: Event) => {
      const on = event.target;
      if (!(on instanceof HTMLElement) || answers.current?.contains(on)) return;
      cameFrom.current = on;
      cameFromSection.current = on.closest("section");
      jumped.current = false;
    };
    document.addEventListener("focusin", note);
    return () => document.removeEventListener("focusin", note);
  }, []);
  useEffect(() => {
    if (!toNotice.current || !notice) return;
    toNotice.current = false;
    // without scrolling: it is stuck to the top of the window, and scrolling to it takes the person away from the form
    jumped.current = focusOn(noticeBox.current, false, true);
  }, [notice, undo]);
  // the answers wrap to many lines on a narrow screen, so the room the page keeps above a control reached by Tab is measured (inventory.css)
  useEffect(() => {
    const box = answers.current;
    if (!box || typeof ResizeObserver === "undefined") return;
    const watch = new ResizeObserver(() => document.documentElement.style.setProperty("--answers-room", `${box.offsetHeight + 16}px`));
    watch.observe(box);
    return () => {
      watch.disconnect();
      document.documentElement.style.removeProperty("--answers-room");
    };
  }, []);
  const { filter, query } = view;
  // a plan that arrives shows the server answers, so a key it could not check is checked again
  const account = useAccount(key, checkKey, plan);
  shown.current = plan !== undefined;
  const writer = mayWrite(account);
  const files = mayDownload(account);

  // COPY-OK: code, not screen text
  const setError = useCallback<SetError>((message, retry = false) => {
    keepPlace();
    setErrorState(message === undefined ? undefined : { message, retry });
  }, []);

  const say = useCallback((message: string | undefined, takeBack?: () => Promise<void>) => {
    // the answer is drawn above everything, and a page not scrolled yet moves the pressed button down and off a short screen
    keepPlace();
    setNotice(message);
    setUndo({ run: takeBack });
  }, []);

  const takeOrders = useCallback((orders: OrderView[]) => setDrafts(new Map(orders.filter((o) => o.status === "draft").map((o) => [o.supplier, o]))), []);

  function show(next: View) {
    // said aloud, so that typing in Find says what it found
    if (plan) announce(`${plan.lines.filter((l) => matchesFilter(l, next.filter) && found(l, next.query)).length} of ${plan.lines.length} variants`);
    setView(next);
    keep(VIEW, next);
  }

  const load = useCallback(
    /** `asked` is the failure Try again was pressed on. */
    async (apiKey: string | undefined, asked?: { message: string; retry: boolean }) => {
      // a failure that reads as the one asked about changes nothing in its alert, so it is said
      const fail = (message: string, retry: boolean) => {
        if (message === asked?.message) announce(message);
        setError(message, retry);
      };
      if (apiKey !== current.current) return;
      const mine = ++reading.current;
      setNoPlan(false);
      if (!apiKey) {
        setPlan(undefined);
        setLoading(false);
        return;
      }
      setLoading(true);
      try {
        const result = await withTimeLimit(() => loadPlanAction({ apiKey }));
        if (mine !== reading.current) return;
        // the failure asked about goes once the figures are read; one that arrived since stays
        if (asked && (result.ok || result.code === "no_plan")) setErrorState((now) => (now === asked ? undefined : now));
        if (result.ok) setPlan(result.plan);
        // a fault on the server says nothing about the account: what was read stays, with what was typed on it
        else if (result.code === "failed" && shown.current) fail(`${result.message} What is below was read earlier and may be out of date.`, true);
        else {
          setPlan(undefined);
          if (result.code === "no_plan") setNoPlan(true);
          else fail(result.message, result.code === "failed");
        }
      } catch (err) {
        if (mine === reading.current) fail(err instanceof TookTooLong ? TOO_LONG : NO_ANSWER, true);
      } finally {
        if (mine === reading.current) setLoading(false);
      }
    },
    [setError],
  );
  useLateWrites(() => {
    setOrdersToken((n) => n + 1);
    void load(current.current);
  });

  useEffect(() => {
    const k = storedKey();
    const kept = recall(VIEW, isView);
    if (kept) setView(kept);
    current.current = k;
    setKey(k);
    setReady(true);
    void load(k);
  }, [load]);

  function onKey(next: string | undefined) {
    // nothing read, made or being made with the old key stays on screen
    current.current = next;
    job.current++;
    stopper.current?.abort();
    setWorking("");
    setCreating("");
    setPlan(undefined);
    setKey(next);
    setDrafts(null);
    setError(undefined);
    say(undefined);
    void load(next);
  }

  /** Read everything again with the same key: the retry after a failure. */
  function again() {
    // the failure and its button stay until the answer, so the keyboard is not thrown to the top
    setOrdersToken((n) => n + 1);
    void load(key, error);
  }

  type Made = Extract<ExportActionResult, { ok: true }>;

  function saveIt(file: Made) {
    saveFile(file.base64, file.filename, file.mimeType);
    say(`Saved ${file.filename}`);
  }

  /** A paste for Sheets goes to the clipboard. A browser that does not allow that gets the file, and is told. */
  async function copyIt(file: Made) {
    try {
      await navigator.clipboard.writeText(textOf(file.base64));
      say("Copied. Open a Google Sheet, choose a cell and paste.");
    } catch {
      saveFile(file.base64, file.filename, file.mimeType);
      say(`This browser did not let the page copy, so ${file.filename} was saved. Open it and copy it into the sheet.`);
    }
  }

  /** A file made by the server: say what is being made, let it be stopped, hand it over when it arrives. */
  async function fetchFile(what: string, make: (stop: AbortSignal) => Promise<ExportActionResult>, deliver: (file: Made) => void | Promise<void> = saveIt) {
    setError(undefined);
    say(undefined);
    startedBy.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const mine = ++job.current;
    const stop = new AbortController();
    stopper.current = stop;
    setWorking(what);
    try {
      const result = await withTimeLimit(() => make(stop.signal));
      if (mine !== job.current) return;
      if (!result.ok) {
        setError(result.message, result.code === "failed");
        return;
      }
      await deliver(result);
    } catch (err) {
      if (mine === job.current) setError(err instanceof TookTooLong ? TOO_LONG : NO_ANSWER, true);
    } finally {
      if (mine === job.current) setWorking("");
    }
  }

  function stopFile() {
    job.current++;
    stopper.current?.abort();
    // back to where the file was asked for: asking again only makes the same file
    focusOn(startedBy.current, true);
    setWorking("");
    say("Stopped. No file was saved.");
  }

  // suppliers whose draft has quantities typed and not saved
  const unsaved = useRef(new Set<string>());
  const takeUnsaved = useCallback((supplier: string, is: boolean) => {
    if (is) unsaved.current.add(supplier);
    else unsaved.current.delete(supplier);
  }, []);

  async function download(format: PoFormat, supplier?: string) {
    if (!key) return;
    if (supplier ? unsaved.current.has(supplier) : unsaved.current.size > 0) {
      say(undefined);
      return setError("Save the new quantities under Purchase orders first, or put them back: the file would hold the old ones.");
    }
    setError(undefined);
    const make = (stop: AbortSignal) => exportPurchaseOrdersAction({ apiKey: key, format, ...(supplier ? { supplier } : {}) }, stop);
    if (format === "sheets") await fetchFile("Making the copy", make, copyIt);
    else await fetchFile("Making the file", make);
  }

  async function exportOrder(orderId: string, format: PoFormat) {
    if (!key) return;
    const make = (stop: AbortSignal) => exportOrderAction({ apiKey: key, orderId, format }, stop);
    if (format === "sheets") await fetchFile("Making the copy", make, copyIt);
    else await fetchFile("Making the file", make);
  }

  /** Work the plan out again from the stock, sales, orders and promotions stored now. */
  async function recalculate() {
    if (!key || recalculating) return;
    setError(undefined);
    say(undefined);
    setRecalculating(true);
    // taken back once the answer is here: an answer quicker than the announcer would otherwise be followed by "Recalculating"
    const unsaid = announce("Recalculating the plan.");
    try {
      const result = await withTimeLimit(() => recalculatePlanAction({ apiKey: key }));
      unsaid();
      if (key !== current.current) return;
      if (!result.ok) {
        setError(result.message, result.code === "failed");
        return;
      }
      say(`Plan recalculated for ${result.asOf}.`);
      setOrdersToken((n) => n + 1);
      await load(key);
    } catch {
      unsaid();
      if (key === current.current) setError("No answer came back. Check the plan's date before trying again.", true);
    } finally {
      setRecalculating(false);
    }
  }

  async function createOrder(supplier: string) {
    const shownDraft = plan?.orders.find((o) => o.supplier === supplier);
    if (!key || creating || !shownDraft) return;
    setError(undefined);
    say(undefined);
    setCreating(supplier);
    try {
      const result = await withTimeLimit(() => createOrderAction({ apiKey: key, supplier, seen: draftSeen(shownDraft) }));
      if (key !== current.current) return;
      if (!result.ok) {
        // refused because what is on screen is out of date: both the orders and the plan are read again
        setError(result.message, result.code === "failed");
        setOrdersToken((n) => n + 1);
        void load(key);
        return;
      }
      made.current = supplier;
      takeOrders(result.orders);
      setOrdersToken((n) => n + 1);
      say(`Draft order made for ${supplier}. Place it below when it is sent.`);
      void load(key);
    } catch {
      if (key !== current.current) return;
      // the order may have been made: the list is read again, so the person sees which it is before pressing again
      setError("No answer came back. Check Purchase orders before making the order again.");
      setDrafts(null);
      setOrdersToken((n) => n + 1);
    } finally {
      setCreating("");
    }
  }

  /** The order a person asks for although the plan suggests none: one slightly short variant at the supplier's smallest quantity. */
  async function orderAnyway(line: LineView, quantity: number) {
    const supplier = line.supplier;
    if (!key || creating || !supplier) return;
    setError(undefined);
    say(undefined);
    setCreating(supplier);
    try {
      const result = await withTimeLimit(() => createShortOrderAction({ apiKey: key, variantId: line.variantId, quantity }));
      if (key !== current.current) return;
      if (!result.ok) {
        setError(result.message, result.code === "failed");
        setOrdersToken((n) => n + 1);
        void load(key);
        return;
      }
      takeOrders(result.orders);
      setOrdersToken((n) => n + 1);
      // the button pressed is gone: the notice takes the focus
      toNotice.current = true;
      say(`Draft order made for ${supplier}. Place it below when it is sent.`);
      void load(key);
    } catch {
      if (key !== current.current) return;
      setError("No answer came back. Check Purchase orders before making the order again.");
      setDrafts(null);
      setOrdersToken((n) => n + 1);
    } finally {
      setCreating("");
    }
  }

  async function downloadWorkbook(settings: { promoFactor?: number; promoFrom?: string; promoTo?: string }) {
    if (!key) return;
    await fetchFile("Making the workbook", (stop) => downloadWorkbookAction({ apiKey: key, ...settings }, stop));
  }

  async function removePromo(promoId: string, entered?: PlanView["promos"][number]) {
    const apiKey = key;
    if (!apiKey || removing.current.has(promoId)) return;
    removing.current.add(promoId);
    // what was removed, kept for Undo. A promotion on one variant can only be entered again by its SKU.
    const was = entered ?? plan?.promos.find((p) => p.id === promoId);
    const again = was && (was.sku || was.name === null) ? was : undefined;
    setError(undefined);
    say(undefined);
    setChanging("Removing the promotion");
    try {
      const result = await withTimeLimit(() => removePromoAction({ apiKey, promoId }));
      // the key changed while this was on its way: its answer is not the new account's
      if (apiKey !== current.current) return void removing.current.delete(promoId);
      if (!result.ok) setError(result.message, result.code === "failed");
      else {
        toNotice.current = again !== undefined;
        const { replanned } = result;
        const said = replanned
          ? "Promotion removed and the plan recalculated without it."
          : replanned === false
            ? "Promotion removed. Press Recalculate plan to leave it out of the figures."
            : "Promotion removed.";
        say(said, again ? () => putBack(apiKey, again, replanned) : undefined);
        if (replanned) setOrdersToken((n) => n + 1);
      }
    } catch {
      if (apiKey !== current.current) return void removing.current.delete(promoId);
      setError("No answer came back. Check the list of promotions.", true);
    } finally {
      setChanging("");
    }
    // the button that was pressed is gone, or about to be: the notice takes the focus when it offers Undo
    if (!toNotice.current) focusOn(promoHeading.current);
    await load(apiKey);
    removing.current.delete(promoId);
  }

  /** The Undo of a removal: the same promotion is entered again. Undo stays until the server says it is back. A plan recalculated without it is recalculated again. */
  async function putBack(apiKey: string, promo: PlanView["promos"][number], replanned?: boolean) {
    if (removing.current.has(promo.id)) return;
    removing.current.add(promo.id);
    setError(undefined);
    say(undefined);
    const offerAgain = (words: string) => say(words, () => putBack(apiKey, promo, replanned));
    const { sku, startsOn, endsOn, factor, note } = promo;
    setChanging("Putting the promotion back");
    try {
      const result = await withTimeLimit(() => addPromoAction({ apiKey, sku: sku ?? undefined, startsOn, endsOn, factor, note: note ?? undefined }));
      if (apiKey !== current.current) return void removing.current.delete(promo.id);
      // already there: an earlier try went through although its answer was lost
      if (result.ok || result.code === "duplicate") {
        const again = replanned ? await withTimeLimit(() => recalculatePlanAction({ apiKey })).catch(() => undefined) : undefined;
        if (apiKey !== current.current) return void removing.current.delete(promo.id);
        say(replanned && !again?.ok ? "Promotion put back. Press Recalculate plan to use it." : "Promotion put back.");
      }
      else {
        setError(result.message, result.code === "failed");
        offerAgain("The promotion is not back yet.");
      }
    } catch {
      if (apiKey !== current.current) return void removing.current.delete(promo.id);
      setError("No answer came back. Check the list of promotions.", true);
      offerAgain("The promotion may not be back yet.");
    } finally {
      setChanging("");
    }
    focusOn(promoHeading.current);
    await load(apiKey);
    removing.current.delete(promo.id);
  }

  /** A promotion was saved: offer to take it back, and read the plan again. */
  async function promoSaved(promoId: string, entered: NewPromo) {
    toNotice.current = true;
    // the plan on screen does not have it yet, so what was typed is what Undo of its removal enters again
    const promo = { id: promoId, sku: entered.sku ?? null, name: null, startsOn: entered.startsOn, endsOn: entered.endsOn, factor: entered.factor, note: entered.note ?? null };
    // the larger factor wins a day two promotions cover, so a smaller one typed to correct it would change nothing there
    const larger = (plan?.promos ?? []).filter((p) => p.factor > promo.factor && p.startsOn <= promo.endsOn && promo.startsOn <= p.endsOn && (!p.sku || !promo.sku || p.sku === promo.sku));
    const covered = larger.length ? ` A factor of ${Math.max(...larger.map((p) => p.factor))} already covers some of these days, and the larger one is used there: remove it to use this one.` : "";
    say(`Promotion saved.${covered} Press Recalculate plan to use it.`, () => removePromo(promoId, promo));
    await load(key);
  }

  /** The save got no answer: read the list, so the person sees whether it is there. */
  async function promoUnknown() {
    setError("No answer came back, so it may still be saved. Check the list before saving it again.", true);
    await load(key);
  }

  /** Take an answer pinned at the top of the window away: it can cover much of a short or zoomed screen. */
  function dismiss(which: "error" | "notice" | "both") {
    const inside = answers.current?.contains(document.activeElement);
    // a failed first read stays: with no plan on screen, taking it away would leave an empty page and no way to try again
    if (which !== "notice" && !(error?.retry && !plan)) setError(undefined);
    if (which !== "error") say(undefined);
    if (inside) goBack();
  }
  /** The keyboard goes back to where the person was before the answers. */
  function goBack(pressable = false) {
    askedNow();
    const heading = cameFromSection.current?.isConnected ? cameFromSection.current.querySelector<HTMLElement>("h2, h3") : null;
    // without scrolling: the person may have read far down the page since
    // a button takes the keyboard itself only where the key that brought it there presses nothing
    if (cameFrom.current?.isConnected) focusOn(cameFrom.current, pressable, true);
    // the button that was pressed is gone: back to the heading over where it was, in view, not to the empty box the notice leaves
    else focusOn(heading ?? promoHeading.current);
  }
  const latestDismiss = useRef(dismiss);
  latestDismiss.current = dismiss;
  const answered = error !== undefined || notice !== undefined;
  useEffect(() => {
    if (!answered) return;
    const escape = (e: globalThis.KeyboardEvent) => {
      // Escape in a question or a box belongs to that: it puts the question away or empties the box
      if (e.key !== "Escape" || (e.target instanceof Element && e.target.closest('[role="alertdialog"], input, select, textarea'))) return;
      latestDismiss.current("both");
    };
    window.addEventListener("keydown", escape);
    return () => window.removeEventListener("keydown", escape);
  }, [answered]);

  const lines = plan ? plan.lines.filter((l) => matchesFilter(l, filter) && found(l, query)) : [];
  const shortages = plan ? plan.lines.filter((l) => l.shortage) : [];
  const unsupplied = plan ? plan.lines.filter((l) => l.status === "no_supplier").length : 0;
  // a cancelled order makes the plan's quantity wrong, and its own warning says to recalculate
  const slightly = plan ? plan.lines.filter((l) => l.slightlyShort && !outdated(l)) : [];
  // the plan's counts and drafts were worked out with the cancelled goods on the way, or the taken back ones on the shelf
  const wrong = !!plan && plan.lines.some(outdated);
  const cancelledSince = !!plan && plan.lines.some(shortOfCancelled);
  const takenBack = !!plan && plan.lines.some((l) => (l.takenBackSince ?? 0) > 0);

  return (
    <>
      <KeyGate
        onSet={(k) => onKey(k ?? undefined)}
        next="Read the exceptions first, then make orders from the drafts."
        account={account}
        readOnly={account.state === "ok" && account.downloads === false ? "A viewer key reads only; an operator or admin key makes orders and promotions." : "A viewer key reads and downloads only; an operator or admin key makes orders and promotions."}
      />

      {/* stays at the top of the window while the page scrolls, so the answer to a button far down is still seen */}
      <div
        className="answers"
        ref={answers}
        onKeyDown={(e) => {
          if (e.key !== "Tab" || !jumped.current) return;
          const ahead = e.shiftKey ? Node.DOCUMENT_POSITION_PRECEDING : Node.DOCUMENT_POSITION_FOLLOWING;
          const on = e.target as Node;
          // the browser goes on to the next button of the answers; past the last one it moves on from where the person was
          if ([...e.currentTarget.querySelectorAll("button:not(:disabled), a[href]")].some((el) => el !== on && on.compareDocumentPosition(el) & ahead)) return;
          goBack(true);
        }}
      >
        {error ? (
          <div className="error">
            <span role="alert">{withFix(error.message)}</span>
            {error.retry ? (
              <button type="button" className="linkish" onClick={again}>
                Try again
              </button>
            ) : null}
            {error.retry && !plan ? null : (
              <button type="button" className="linkish" onClick={() => dismiss("error")}>
                Dismiss
              </button>
            )}
          </div>
        ) : undefined}
        {/* the words live in a region that is always there, so a screen reader hears them arrive */}
        <div ref={noticeBox} className={notice ? "ok-note" : undefined}>
          <span role="status">{notice}</span>
          {notice && undo.run ? (
            <button type="button" className="linkish" onClick={() => void undo.run?.()}>
              Undo
            </button>
          ) : null}
          {notice ? (
            <button type="button" className="linkish" onClick={() => dismiss("notice")}>
              Dismiss
            </button>
          ) : null}
        </div>
        {working ? <Waiting what={working} onStop={stopFile} /> : undefined}
      </div>
      {loading && !plan ? <Waiting what="Loading the stored plan" /> : undefined}
      {noPlan ? (
        <div className="empty">
          <p>{NO_PLAN}{writer ? "" : " Ask someone with an operator or admin key to do it, then press Check again."}</p>
          {writer ? (
            <StockSetup
              changed={again}
              read={(words) => {
                toNotice.current = true;
                say(words);
              }}
            />
          ) : null}
          <button type="button" className="linkish" onClick={again}>
            Check again
          </button>
        </div>
      ) : undefined}

      {plan ? (
        <>
          <p className="sub" data-testid="plan-date">
            Plan for {plan.asOf}, {plan.tenantName}. {plan.alerts.length === 0 ? "No alerts raised so far." : null}
          </p>
          {planAge(plan.asOf) ? (
            <p className="inv-note bad">
              This plan is {planAge(plan.asOf)} days old, so cover and run out dates are counted from {plan.asOf} and the shop has moved since.
              {writer ? " Read stock from the store to make a new one." : ""}
            </p>
          ) : null}
          {staleRead(plan.lines, plan.asOf) ? (
            <p className="inv-note bad">
              Stock was last read on {staleRead(plan.lines, plan.asOf)}, so what has sold or arrived in the shop since is not in these figures.
              {writer ? " Read stock from the store to bring them up to date." : ""}
            </p>
          ) : null}
          {cancelledSince ? (
            <p className="inv-note bad">
              An order this plan counted on was cancelled, so some suggested quantities are too low or missing.{" "}
              {writer ? "Press Recalculate plan to get them." : "They are right again once the plan is recalculated."}
            </p>
          ) : null}
          {takenBack ? (
            <p className="inv-note bad">
              A receipt this plan counted was taken back, so its stock, shortages and suggested quantities count goods that did not arrive.{" "}
              {writer ? "Press Recalculate plan to put them right." : "They are right again once the plan is recalculated."}
            </p>
          ) : null}
          {unsupplied > 0 ? (
            <p className="inv-note">
              {plural(unsupplied, "variant")} {unsupplied === 1 ? "has" : "have"} no supplier, so no shortage is worked out for {unsupplied === 1 ? "it" : "them"} and nothing is drafted.
              {writer ? " Name one under Suppliers and lead times." : ""}
            </p>
          ) : null}
          {writer ? (
            <div className="inv-actions">
              <button type="button" disabled={!ready} aria-disabled={recalculating || undefined} onClick={() => void recalculate()}>
                {recalculating ? "Recalculating" : "Recalculate plan"}
              </button>
              <StockSetup
                changed={() => {
                  // every change made there works the plan out again
                  setNotice(recalculated);
                  return key ? load(key) : undefined;
                }}
              />
            </div>
          ) : null}
          {plan.noStore ? (
            <p className="inv-note bad">
              {plan.noStore === "disconnected" ? "The store is disconnected" : "No store is connected"}, so there is no stock to plan.{" "}
              {account.state === "ok" && account.role === "admin" ? <Link href="/access">Connect a store</Link> : "An admin connects one."}
            </p>
          ) : null}
          {plan.alerts.length > 0 ? (
            <details className="inv-alerts">
              <summary>{plural(plan.alerts.length, "alert")} raised so far</summary>
              <ul>
                {plan.alerts.map((a) => (
                  <li key={`${a.kind} ${a.eventRef} ${a.sku ?? a.product} ${a.raisedAt}`}>
                    {a.asOf}: {a.product}
                    {a.sku ? ` (${a.sku})` : ""}, {SHORTAGE_TEXT[a.kind].toLowerCase()}
                  </li>
                ))}
              </ul>
            </details>
          ) : null}
          <section className="cards" aria-label="Summary">
            <KpiCard label="Variants" value={String(plan.summary.variants)} />
            <KpiCard label="Shortages" value={String(plan.summary.shortages)} hint="short on cover or out of stock" />
            <KpiCard label="To reorder" value={String(plan.summary.toReorder)} hint={cancelledSince ? "counted before the cancelled order: recalculate" : wrong ? "counted before the receipt was taken back: recalculate" : undefined} />
            <KpiCard label="Best sellers" value={String(plan.summary.bestSellers)} />
            <KpiCard label="Rising" value={String(plan.summary.rising)} />
            <KpiCard label="Slow movers" value={String(plan.summary.slowMovers)} />
          </section>

          <nav aria-label="Sections of this page" className="jumps">
            <a href="#exceptions">Exceptions</a>
            <a href="#orders">Order drafts</a>
            <a href="#po-tracking">Purchase orders</a>
            <a href="#planning">Planning table</a>
            <a href="#promo">Promotion</a>
          </nav>

          <section className="inv-section" aria-labelledby="exceptions">
            <h2 id="exceptions">Exceptions</h2>
            {shortages.length === 0 ? (
              <p className="empty">{plan.noStore ? "No stock to check." : "Nothing is short against its lead time."}</p>
            ) : (
              <>
                <WideTable label="Short variants, scrollable" cue="inv-note inv-cue" wrap="table-wrap inv-wide">
                  <table>
                    <thead>
                      <tr>
                        <th>Variant</th>
                        <th>Problem</th>
                        <th>On the way</th>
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
                          <th scope="row">{l.name}</th>
                          <td>
                            <span className="inv-tag short">{l.shortage ? SHORTAGE_TEXT[l.shortage] : ""}</span>
                          </td>
                          <td>
                            <OnTheWay line={l} />
                          </td>
                          <td>{coverText(l.coverDays)}</td>
                          <td>{l.leadTimeDays === null ? "-" : `${l.leadTimeDays} days`}</td>
                          <td>{l.stockoutDate ?? "-"}</td>
                          <td>{suggestedText(l)}</td>
                          <td>{l.supplier ?? "-"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </WideTable>
              </>
            )}
          </section>

          <section className="inv-section" aria-labelledby="orders">
            <h2 id="orders">Purchase order drafts</h2>
            {slightly.map((l) => {
              const { by, smallest } = l.slightlyShort as { by: number; smallest: number };
              return (
                <div key={l.variantId}>
                  <p className="inv-note">
                    {l.name} is slightly short: {by} below the plan. The smallest order {l.supplier} takes is {smallest}.
                    {drafts?.has(l.supplier ?? "") ? ` Its draft order is under Purchase orders.` : ""}
                  </p>
                  {writer && drafts && !drafts.has(l.supplier ?? "") ? (
                    <div className="inv-actions">
                      <button type="button" disabled={!ready} aria-disabled={creating !== "" || undefined} onClick={() => void orderAnyway(l, smallest)}>
                        Order {smallest} x {l.name} anyway
                      </button>
                    </div>
                  ) : undefined}
                </div>
              );
            })}
            {plan.orders.length === 0 ? (
              slightly.length > 0 && !wrong ? null : (
                <p className="empty">{plan.noStore ? "No stock to order for." : wrong ? "Recalculate the plan to see what needs ordering." : "Nothing needs ordering from a supplier."}</p>
              )
            ) : (
              <>
                <div className="inv-orders">
                  {plan.orders.map((o) => {
                    // once a draft is saved, it is what will be sent: its quantities are shown, not the plan's suggestion
                    const saved = drafts?.get(o.supplier);
                    const total = saved ? saved.total : o.total;
                    const without = saved ? saved.linesWithoutCost : o.linesWithoutCost;
                    const lines = saved ? saved.lines.map((l) => ({ sku: l.sku ?? "", description: l.description, quantity: l.ordered })) : o.lines;
                    return (
                    <div className="inv-order" key={o.supplier} data-testid={`po-${o.supplier}`}>
                      <h3>{o.supplier}</h3>
                      <div className="muted">
                        Lead time {o.leadTimeDays} days, expected {saved?.expectedOn ?? o.expectedOn}
                        {total ? `, ${total}` : ""}
                      </div>
                      {saved ? <p className="inv-note">Saved as order {orderRef(saved.id)}. These quantities and files are the saved ones.</p> : undefined}
                      <ul>
                        {lines.map((l) => (
                          <li key={l.sku + l.description}>
                            {l.quantity} x {l.description}
                            {l.sku ? ` (${l.sku})` : ""}
                          </li>
                        ))}
                      </ul>
                      {without > 0 ? <p className="inv-note">{plural(without, "line")} without a unit cost, left out of the total.</p> : undefined}
                      {writer && drafts?.has(o.supplier) ? (
                        <p
                          className="inv-note"
                          tabIndex={-1}
                          ref={(el) => {
                            if (el && made.current === o.supplier) {
                              made.current = "";
                              focusOn(el);
                            }
                          }}
                        >
                          {o.supplier} has a draft order under Purchase orders. Place or cancel it before making another.
                        </p>
                      ) : undefined}
                      <div className="inv-actions">
                        {writer && drafts && !drafts.has(o.supplier) ? (
                          <button type="button" disabled={!ready} aria-disabled={creating !== "" || undefined} onClick={() => void createOrder(o.supplier)}>
                            {creating === o.supplier ? `Creating order for ${o.supplier}` : `Create order for ${o.supplier}`}
                          </button>
                        ) : undefined}
                        {files ? (
                          <>
                            <button type="button" disabled={!ready} onClick={() => void download("csv", o.supplier)}>
                              CSV for {o.supplier}
                            </button>
                            <button type="button" disabled={!ready} onClick={() => void download("xlsx", o.supplier)}>
                              Excel for {o.supplier}
                            </button>
                            <button type="button" disabled={!ready} onClick={() => void download("sheets", o.supplier)}>
                              Sheets paste for {o.supplier}
                            </button>
                          </>
                        ) : undefined}
                      </div>
                    </div>
                    );
                  })}
                </div>
                {files ? (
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
                ) : undefined}
                <p className="inv-note">A draft is for you to approve and send.</p>
              </>
            )}
          </section>

          <PurchaseOrders apiKey={key} ready={ready} writer={writer} reloadToken={ordersToken} setError={setError} setNotice={say} onOrders={takeOrders} onChanged={() => void load(key)} onExport={(orderId, format) => void exportOrder(orderId, format)} onUnsaved={takeUnsaved} mayExport={files} />

          {files ? <WorkbookForm ready={ready} onDownload={downloadWorkbook} /> : <p className="inv-note">{DOWNLOADS_OFF}</p>}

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
            <WideTable label="All variants, scrollable" cue="inv-note inv-cue" wrap="table-wrap inv-wide">
              <table>
                <thead>
                  <tr>
                    <SortHead label="Variant" column="name" sort={sort} onSort={setSort} />
                    <SortHead label="Order" column="suggestedQty" sort={sort} onSort={setSort} />
                    <th>Class</th>
                    <th>Label</th>
                    <SortHead label="On hand" column="available" sort={sort} onSort={setSort} />
                    <SortHead label="Sold per day" column="velocity" sort={sort} onSort={setSort} />
                    <th>Trend</th>
                    <SortHead label="Cover (days)" column="coverDays" sort={sort} onSort={setSort} />
                    <th>Lead time</th>
                    <th>Safety stock</th>
                    <th>Reorder point</th>
                    <SortHead label="Revenue, all time" column="revenueValue" sort={sort} onSort={setSort} />
                  </tr>
                </thead>
                <tbody>
                  {sortLines(lines, sort).map((l) => (
                    <tr key={l.variantId}>
                      <th scope="row">
                        {l.name}
                        {l.sku ? <span className="muted"> {l.sku}</span> : undefined}
                        {STATUS_TEXT[l.status] ? <div className="muted">{STATUS_TEXT[l.status]}</div> : undefined}
                      </th>
                      <td>{outdated(l) || l.suggestedQty > 0 || l.slightlyShort ? suggestedText(l) : "-"}</td>
                      <td>{l.abcClass}</td>
                      <td>
                        <span className={`inv-tag ${l.label}`}>{LABEL_TEXT[l.label]}</span>
                      </td>
                      <td>
                        {l.available}
                        {l.incoming > 0 ? <span className="muted"> {inboundText(l)}</span> : undefined}
                        {l.inboundLate ? <span className="inv-tag short"> Late</span> : undefined}
                        {l.inboundCancelled ? <span className="muted"> {l.inboundCancelled} cancelled since the plan</span> : undefined}
                        {l.takenBackSince ? <span className="muted"> {l.takenBackSince} taken back since the plan, still counted as on hand</span> : undefined}
                        {l.openSince > 0 ? <span className="muted"> +{l.openSince} ordered since the plan</span> : undefined}
                        {l.receivedSince > 0 ? <span className="muted"> {l.receivedSince} received since the plan</span> : undefined}
                      </td>
                      <td>
                        {velocityText(l.velocity)}
                        <div className="inv-basis">{basisText(l.countedDays, l.windowDays, l.outDays, l.unknownDays)}</div>
                      </td>
                      <td>{trendText(l.trendRatio, l.label)}</td>
                      <td className={l.shortage ? "bad" : undefined}>
                        {coverText(l.coverDays)}
                        {/* a word beside the colour */}
                        {l.shortage ? " short" : ""}
                      </td>
                      <td>{l.leadTimeDays === null ? "-" : `${l.leadTimeDays}`}</td>
                      <td>{l.safetyStock ?? "-"}</td>
                      <td>{l.reorderPoint ?? "-"}</td>
                      <td>{l.revenue}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </WideTable>
            <p className="inv-note">Sold per day counts only days on sale. The days used are written under each figure.</p>
          </section>

          <section className="inv-section" aria-labelledby="promo">
            <h2 id="promo" ref={promoHeading} tabIndex={-1}>
              Promotion
            </h2>
            {writer ? <PromoForm listed={plan.promos.length} apiKey={key} ready={ready} onSaved={promoSaved} onUnknown={promoUnknown} setError={setError} setNotice={say} /> : undefined}
            {changing ? <Waiting what={changing} /> : undefined}
            <PromoList promos={plan.promos} onRemove={writer ? removePromo : undefined} />
          </section>
        </>
      ) : undefined}
    </>
  );
}

/** Every promotion that was entered, so a wrong one can be taken out after the Undo beside the notice is gone. */
function PromoList({ promos, onRemove }: { promos: PlanView["promos"]; onRemove?: (promoId: string) => Promise<void> }) {
  if (promos.length === 0) return <p className="inv-note">No promotion is entered.</p>;
  return (
    <ul className="inv-promos" aria-label="Entered promotions">
      {promos.map((p) => {
        const what = `${p.name ?? "All variants"}${p.sku ? ` (${p.sku})` : ""}, factor ${p.factor}, ${p.startsOn} to ${p.endsOn}`;
        return (
          <li key={p.id}>
            <span>
              {what}
              {p.note ? <span className="muted"> {p.note}</span> : undefined}
            </span>
            {onRemove ? (
              <button type="button" className="linkish" aria-label={`Remove promotion: ${what}`} onClick={() => void onRemove(p.id)}>
                Remove
              </button>
            ) : undefined}
          </li>
        );
      })}
    </ul>
  );
}

type Problem = { field: string; text: string };

type NewPromo = { sku?: string; startsOn: string; endsOn: string; factor: number; note?: string };

/** The message of a refused field, tied to it, and focus on it. */
function useProblem(form: RefObject<HTMLFormElement | null>, id: string) {
  // COPY-OK: code, not screen text
  // counted, so that the same sentence refused again is a new line and is read out again
  const [refused, setRefused] = useState<{ problem?: Problem; n: number }>({ n: 0 });
  const problem = refused.problem;
  const setProblem = useCallback((next: Problem | undefined) => setRefused((was) => ({ problem: next, n: next ? was.n + 1 : was.n })), []);
  useEffect(() => {
    // COPY-OK: a selector in code, not screen text
    if (problem) focusOn(form.current?.querySelector<HTMLInputElement>(`[name="${problem.field}"]`));
  }, [form, problem]);
  const marks = (field: string) => (problem?.field === field ? { "aria-invalid": true, "aria-describedby": id } : {});
  const message = problem ? (
    <p className="inv-note bad" role="alert" id={id} key={refused.n}>
      {problem.text}
    </p>
  ) : undefined;
  return { setProblem, marks, message };
}

type PromoProps = {
  apiKey: string | undefined;
  ready: boolean;
  onSaved: (promoId: string, entered: NewPromo) => Promise<void>;
  onUnknown: () => Promise<void>;
  setError: SetError;
  setNotice: (message: string | undefined) => void;
};

// COPY-OK: the field labels, as code
const PROMO_FIELDS: Record<string, string> = { sku: "SKU", startsOn: "From", endsOn: "To", factor: "Factor", note: "Note" };

/** A dated promotion factor, entered by a person; the next plan run multiplies the forecast by it. */
function PromoForm({ apiKey, ready, onSaved, onUnknown, setError, setNotice, listed }: PromoProps & { listed: number }) {
  // the form leaves the page with the plan, at a change of key: an answer that arrives after that is dropped
  const here = useRef(true);
  useEffect(() => {
    here.current = true;
    return () => {
      here.current = false;
    };
  }, []);
  const [sku, setSku, holdSku] = useKept("promo-sku", "");
  const [startsOn, setStartsOn, holdStartsOn] = useKept("promo-startsOn", "");
  const [endsOn, setEndsOn, holdEndsOn] = useKept("promo-endsOn", "");
  const [factor, setFactor, holdFactor] = useKept("promo-factor", "1.5");
  const [note, setNote, holdNote] = useKept("promo-note", "");
  const [busy, setBusy] = useState(false);
  const one = useOnePress(busy);
  // COPY-OK: code, not screen text
  const form = useRef<HTMLFormElement>(null);
  const { setProblem, marks, message } = useProblem(form, "promo-problem");
  // a promotion added or removed beside the form makes an old refusal about it stale
  const [counted, setCounted] = useState(listed);
  if (counted !== listed) {
    setCounted(listed);
    setProblem(undefined);
  }

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (one.turnedAway(JSON.stringify([sku, startsOn, endsOn, factor, note]))) return;
    setError(undefined);
    setNotice(undefined);
    setProblem(undefined);
    const half = (["startsOn", "endsOn"] as const).find((name) => (form.current?.elements.namedItem(name) as HTMLInputElement | null)?.validity.badInput);
    if (half) return setProblem({ field: half, text: `${PROMO_FIELDS[half]}: ${UNFINISHED_DATE}` });
    const draft = { sku: sku || undefined, startsOn, endsOn, factor: Number(factor), note: note || undefined };
    const checked = promoFormSchema.safeParse(draft);
    if (!checked.success) {
      const issue = checked.error.issues[0];
      const field = String(issue?.path[0] ?? "startsOn");
      // COPY-OK: the field's label and one reason, joined in code
      setProblem({ field, text: `${PROMO_FIELDS[field] ?? "Promotion"}: ${issue?.message ?? "Check this field."}` });
      return;
    }
    if (!apiKey) {
      setError("Add your key above first.");
      return;
    }
    setBusy(true);
    // on its way: a return to the page must not offer the same promotion for a second press
    const again = [holdSku(), holdStartsOn(), holdEndsOn(), holdFactor(), holdNote()];
    try {
      const result = await withTimeLimit(() => addPromoAction({ ...checked.data, apiKey }));
      if (!result.ok) again.forEach((write) => write());
      if (!here.current) return;
      if (!result.ok) {
        const field = Object.keys(result.fieldErrors ?? {})[0];
        if (field && PROMO_FIELDS[field]) setProblem({ field, text: `${PROMO_FIELDS[field]}: ${result.message}` });
        else setError(result.message, result.code === "failed");
        return;
      }
      // emptied, so that a second press cannot enter the same promotion again; what was typed since is for the next one and stays
      setSku((now) => (now === sku ? "" : now));
      setStartsOn((now) => (now === startsOn ? "" : now));
      setEndsOn((now) => (now === endsOn ? "" : now));
      setFactor((now) => (now === factor ? "1.5" : now));
      setNote((now) => (now === note ? "" : now));
      await onSaved(result.promoId, checked.data);
    } catch {
      if (here.current) await onUnknown();
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <p className="sub">A factor of 1.5 means half as much again. Leave the SKU empty for all variants.</p>
      <p className="inv-note">The factor is above 0 and at most 20. A promotion runs for at most a year. Where two cover the same day, the larger factor is used.</p>
      <form data-kept="state" className="inv-form" ref={form} onSubmit={(e) => void held(() => submit(e))} noValidate>
        <label>
          SKU
          <input name="sku" value={sku} maxLength={80} onChange={(e) => setSku(e.target.value)} placeholder="all variants" {...marks("sku")} />
        </label>
        <label>
          From
          <input name="startsOn" type="date" value={startsOn} onChange={(e) => setStartsOn(e.target.value)} {...marks("startsOn")} />
        </label>
        <label>
          To
          <input name="endsOn" type="date" value={endsOn} onChange={(e) => setEndsOn(e.target.value)} {...marks("endsOn")} />
        </label>
        <label>
          Factor
          <input name="factor" inputMode="decimal" value={factor} onChange={(e) => setFactor(e.target.value)} {...marks("factor")} />
        </label>
        <label>
          Note
          <input name="note" value={note} maxLength={200} onChange={(e) => setNote(e.target.value)} {...marks("note")} />
        </label>
        <button type="submit" className="primary" disabled={!ready} aria-disabled={busy || undefined}>
          {busy ? "Saving" : "Save promotion"}
        </button>
      </form>
      {one.note}
      {message}
    </>
  );
}

type WorkbookProps = {
  ready: boolean;
  onDownload: (settings: { promoFactor?: number; promoFrom?: string; promoTo?: string }) => Promise<void>;
};

/** The plan as an Excel workbook with live formulas. The promotion is optional: left empty it starts from the one entered for all variants, if any. */
function WorkbookForm({ ready, onDownload }: WorkbookProps) {
  const [factor, setFactor] = useKept("workbook-factor", "");
  const [from, setFrom] = useKept("workbook-from", "");
  const [to, setTo] = useKept("workbook-to", "");
  const [busy, setBusy] = useState(false);
  const one = useOnePress(busy);
  // COPY-OK: code, not screen text
  const form = useRef<HTMLFormElement>(null);
  const { setProblem, marks, message } = useProblem(form, "workbook-problem");

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (one.turnedAway(JSON.stringify([factor, from, to]))) return;
    setProblem(undefined);
    // a date filled in only in part reads as empty, and the file would be made without the promotion
    const half = (["promoFrom", "promoTo"] as const).find((name) => (form.current?.elements.namedItem(name) as HTMLInputElement | null)?.validity.badInput);
    if (half) return setProblem({ field: half, text: UNFINISHED_DATE });
    const checked = workbookSettingsSchema.safeParse({
      promoFactor: factor === "" ? undefined : Number(factor),
      promoFrom: from === "" ? undefined : from,
      promoTo: to === "" ? undefined : to,
    });
    if (!checked.success) {
      const issue = checked.error.issues[0];
      setProblem({ field: String(issue?.path[0] ?? "promoFactor"), text: issue?.message ?? "Check the workbook settings." });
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
      <p className="sub">Excel with live formulas you can change. Leave all three promotion fields empty to use the one entered for all products. A promotion entered for a single product is not in the workbook.</p>
      <p className="inv-note">A promotion needs a factor above 0 and at most 20, a start date and an end date.</p>
      <form data-kept="state" className="inv-form" ref={form} onSubmit={(e) => void held(() => submit(e))} noValidate>
        <label>
          Promotion factor
          <input name="promoFactor" inputMode="decimal" value={factor} onChange={(e) => setFactor(e.target.value)} placeholder="as entered" {...marks("promoFactor")} />
        </label>
        <label>
          Promotion from
          <input name="promoFrom" type="date" value={from} onChange={(e) => setFrom(e.target.value)} {...marks("promoFrom")} />
        </label>
        <label>
          Promotion to
          <input name="promoTo" type="date" value={to} onChange={(e) => setTo(e.target.value)} {...marks("promoTo")} />
        </label>
        <button type="submit" className="primary" disabled={!ready} aria-disabled={busy || undefined}>
          {busy ? "Preparing" : "Download workbook"}
        </button>
      </form>
      {one.note}
      {message}
    </section>
  );
}
