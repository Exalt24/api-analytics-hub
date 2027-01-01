// @vitest-environment jsdom
/**
 * The live-use review of 2026-12-31: an old stock plan read as today's, a chart drawing a fall the page does not claim, only last month's deck on offer,
 * and nothing on the dashboard about a product that has run out. The calls to the server are stand-ins.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import Dashboard from "@/app/page";
import { InventoryPanel } from "@/components/InventoryPanel";
import { MonthlyEmail } from "@/components/MonthlyEmail";
import { FirstReads, useLoaded } from "@/components/operations/shared";
import { intoView } from "@/lib/focus";
import { lastMonths } from "@/lib/history";
import type { KpiPoint } from "@/lib/api";
import type { LineView, PlanView } from "@/lib/inventory/view";

const server = vi.hoisted(() => ({
  me: vi.fn(), kpis: vi.fn(), connections: vi.fn(), runs: vi.fn(), disputes: vi.fn(), mailSchedule: vi.fn(), deckStores: vi.fn(), downloadDeck: vi.fn(),
}));
const actions = vi.hoisted(() => ({ loadPlanAction: vi.fn(), loadOrdersAction: vi.fn(), accountAction: vi.fn() }));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...server } };
});
vi.mock("@/app/inventory/actions", () => actions);
vi.mock("@/app/account-actions", () => ({ accountAction: actions.accountAction }));
vi.mock("next/link", () => ({ default: (props: React.AnchorHTMLAttributes<HTMLAnchorElement>) => <a {...props} /> }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;

const daysAgo = (n: number) => new Date(Date.now() - n * 86_400_000).toISOString().slice(0, 10);
const line = (over: Partial<LineView>): LineView => ({
  variantId: "v1", name: "Studio Tee", sku: "TEE-1", supplier: "Acme Goods", status: "ok", stockReadOn: null, available: 10, incoming: 0, velocity: 2, velocitySd: 0,
  countedDays: 20, outDays: 0, unknownDays: 0, windowDays: 28, trendRatio: null, revenue: "USD 1,000.00", coverDays: 5, forecastCoverDays: 5, stockoutDate: null, leadTimeDays: 9,
  safetyStock: 0, reorderPoint: 18, needsReorder: false, suggestedQty: 0, orderedSince: 0, receivedSince: 0, openSince: 0, revenueValue: 0, abcClass: "A", label: "best_seller",
  shortage: null, inboundSource: "none", inboundExpectedOn: null, inboundLate: false, ...over,
});
const planOf = (asOf: string, lines: LineView[]): PlanView => ({
  tenantName: "Alpha Outfitters", asOf, summary: { variants: lines.length, shortages: 0, toReorder: 0, bestSellers: 1, rising: 0, slowMovers: 0 }, lines, alerts: [], orders: [], promos: [],
});

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  for (const mock of [...Object.values(server), ...Object.values(actions)]) mock.mockReset();
  server.me.mockResolvedValue({ role: "admin", account: "Alpha Outfitters", slug: "alpha" });
  server.connections.mockResolvedValue({ connections: [] });
  server.runs.mockResolvedValue({ runs: [] });
  server.disputes.mockResolvedValue({ queue: [] });
  actions.accountAction.mockResolvedValue({ state: "ok", role: "admin" });
  actions.loadOrdersAction.mockResolvedValue({ ok: true, orders: [] });
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
});

const mount = async (node: React.ReactNode) => {
  await act(async () => root.render(node));
  await act(async () => undefined);
  await act(async () => undefined);
};

describe("a product that has run out", () => {
  it("is said on the dashboard, with the day of the plan and a way to it", async () => {
    server.kpis.mockResolvedValue({ window_days: 30, metrics: ["orders"], today: "2026-12-31", last_synced_at: null, points: [] });
    actions.loadPlanAction.mockResolvedValue({ ok: true, plan: planOf("2026-12-30", [line({ shortage: "out_of_stock" }), line({ variantId: "v2", shortage: "cover_below_lead_time" }), line({ variantId: "v3" })]) });
    await mount(<Dashboard />);
    expect(host.textContent).toContain("1 variant is out of stock and 1 more is running short, on the stock plan of 30 December 2026. Open Inventory");
    expect(host.querySelector('a[href="/inventory"]')).not.toBeNull();
  });

  it("is not said to be all when the plan still counts goods that were taken back or cancelled", async () => {
    server.kpis.mockResolvedValue({ window_days: 30, metrics: ["orders"], today: "2026-12-31", last_synced_at: null, points: [] });
    for (const undone of [{ takenBackSince: 408 }, { inboundCancelled: 408 }]) {
      actions.loadPlanAction.mockResolvedValue({ ok: true, plan: planOf("2026-12-30", [line(undone)]) });
      await mount(<Dashboard key={Object.keys(undone)[0]} />);
      expect(host.textContent).toContain("The stock plan of 30 December 2026 still counts goods that were cancelled or taken back, so more may be short than it says. Open Inventory");
    }
  });

  it("is not said when nothing is short or there is no plan", async () => {
    server.kpis.mockResolvedValue({ window_days: 30, metrics: ["orders"], today: "2026-12-31", last_synced_at: null, points: [] });
    actions.loadPlanAction.mockResolvedValue({ ok: false, code: "no_plan", message: "No plan." });
    await mount(<Dashboard />);
    expect(host.textContent).not.toContain("stock plan of");
  });
});

describe("an old stock plan", () => {
  it("says how old it is", async () => {
    actions.loadPlanAction.mockResolvedValue({ ok: true, plan: planOf(daysAgo(10), [line({})]) });
    await mount(<InventoryPanel />);
    expect(host.textContent).toContain("This plan is 10 days old, so cover and run out dates are counted from");
  });

  it("says nothing on the day after it was made", async () => {
    actions.loadPlanAction.mockResolvedValue({ ok: true, plan: planOf(daysAgo(1), [line({})]) });
    await mount(<InventoryPanel />);
    expect(host.textContent).not.toContain("days old");
  });
});

describe("two periods that do not hold the same stores", () => {
  it("draw no earlier bars under the sentence that says so", async () => {
    const point = (day: string, value: number): KpiPoint => ({ observed_on: day, metric_key: "orders", value_numeric: value, currency: null });
    const days = (from: number, count: number) => Array.from({ length: count }, (_, i) => new Date(Date.UTC(2026, 11, from + i)).toISOString().slice(0, 10));
    server.kpis.mockResolvedValue({
      window_days: 7, metrics: ["orders"], today: "2026-12-30", last_synced_at: null,
      points: days(24, 7).map((d) => point(d, 10)), earlier_points: days(16, 8).map((d) => point(d, 18)),
      disconnected: [{ label: "Pop-up store", last: "2026-12-22" }],
    });
    actions.loadPlanAction.mockResolvedValue({ ok: false, code: "no_plan", message: "No plan." });
    await mount(<Dashboard />);
    const drawn = [...host.querySelectorAll("rect.trend-before")];
    expect(drawn.length).toBeGreaterThan(0);
    expect(drawn.every((r) => r.getAttribute("height") === "0")).toBe(true);
    expect(host.textContent).toContain("No earlier days are drawn behind these, since the two periods do not hold the same stores.");
  });
});

describe("the deck of an earlier month", () => {
  it("can be asked for, with that month's own stores", async () => {
    const [, ended, older] = lastMonths(new Date());
    server.mailSchedule.mockResolvedValue({ available: true, mail_set: true, schedule: null, last_sent: null, stores: 1, decks: [{ connection_id: "a", name: "Main shop" }] });
    server.deckStores.mockResolvedValue({ decks: [{ connection_id: "a", name: "Main shop" }, { connection_id: "b", name: "Pop-up store" }] });
    server.downloadDeck.mockResolvedValue(new Blob(["x"]));
    URL.createObjectURL = () => "blob:x";
    URL.revokeObjectURL = () => undefined;
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    await mount(<MonthlyEmail apiKey="aah_admin_key_1" writer />);
    const select = [...host.querySelectorAll("select")].find((s) => s.closest("label")?.textContent?.startsWith("Month of the deck"))!;
    expect(select.value).toBe(ended);
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")?.set?.call(select, older);
      select.dispatchEvent(new Event("change", { bubbles: true }));
    });
    await act(async () => undefined);
    const button = [...host.querySelectorAll("button")].find((b) => b.textContent?.includes("Pop-up store"))!;
    await act(async () => button.click());
    expect(server.deckStores).toHaveBeenCalledWith(older);
    expect(server.downloadDeck).toHaveBeenCalledWith(older, "b");
  });
});

describe("a monthly report that could not go out", () => {
  it("is said on the dashboard with a way to it, and only then", async () => {
    server.kpis.mockResolvedValue({ window_days: 30, metrics: ["orders"], today: "2026-12-31", last_synced_at: null, points: [] });
    actions.loadPlanAction.mockResolvedValue({ ok: false, code: "no_plan", message: "No plan." });
    server.mailSchedule.mockResolvedValue({ available: true, mail_set: true, schedule: null, last_sent: null, problem: null });
    await mount(<Dashboard />);
    expect(host.textContent).not.toContain("monthly report email has a problem");
    act(() => root.unmount());
    root = createRoot(host);
    server.mailSchedule.mockResolvedValue({ available: true, mail_set: true, schedule: null, last_sent: null, problem: "No report for October 2026: nothing was synced." });
    await mount(<Dashboard />);
    expect(host.textContent).toContain("The monthly report email has a problem. Open Reports to see it");
    expect(host.querySelector('a[href="/reports"]')).not.toBeNull();
  });
});

describe("a link to one section of Operations", () => {
  let answer: { ok: () => void; no: () => void };
  const read = () => new Promise<number>((resolve, reject) => (answer = { ok: () => resolve(1), no: () => reject(new Error("down")) }));
  const Section = () => {
    useLoaded(read);
    return (
      <>
        <input aria-label="Order number" />
        <h2 id="shipments-heading">Shipments</h2>
      </>
    );
  };
  const page = (arrived: { current: boolean }, key = "a") => (
    <FirstReads key={key} arrived={arrived}>
      <Section />
    </FirstReads>
  );
  const heading = () => host.querySelector("#shipments-heading");
  beforeEach(() => window.history.replaceState(null, "", "#shipments-heading"));
  afterEach(() => window.history.replaceState(null, "", window.location.pathname));

  it("goes there once, and not again when another client's key is chosen", async () => {
    const arrived = { current: false };
    await mount(page(arrived));
    await act(async () => answer.ok());
    expect(document.activeElement).toBe(heading());
    (document.activeElement as HTMLElement).blur();
    await mount(page(arrived, "b"));
    await act(async () => answer.ok());
    expect(document.activeElement).toBe(document.body);
  });

  it("leaves a person who is typing where they are", async () => {
    await mount(page({ current: false }));
    const box = host.querySelector("input")!;
    box.focus();
    await act(async () => answer.ok());
    expect(document.activeElement).toBe(box);
  });

  it("stays by the sentence when the read fails", async () => {
    await mount(page({ current: false }));
    await act(async () => answer.no());
    expect(host.querySelector('[role="alert"]')).not.toBeNull();
    expect(document.activeElement).toBe(document.body);
  });
});

describe("a sentence brought into view", () => {
  it("does not leave the box it answers above the window", () => {
    host.innerHTML = '<input /><p>Refused.</p>';
    const [box, said] = [host.querySelector("input")!, host.querySelector("p")!];
    const shown: Element[] = [];
    said.scrollIntoView = () => void shown.push(said);
    box.scrollIntoView = () => void shown.push(box);
    box.getBoundingClientRect = () => ({ top: -125 }) as DOMRect;
    window.dispatchEvent(new MouseEvent("click"));
    box.focus();
    intoView(said);
    expect(shown).toEqual([said, box]);
  });
});

