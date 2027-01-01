// @vitest-environment jsdom
/** What the thirty third review round found on the dashboard, Inventory, Access, Operations and Publishing. The server is a stand-in. */
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import Dashboard from "@/app/page";
import { AccessPanel } from "@/components/AccessPanel";
import { DisputesDue } from "@/components/DisputesDue";
import { InventoryPanel } from "@/components/InventoryPanel";
import { DisputesSection } from "@/components/operations/DisputesSection";
import { receiptsCsv } from "@/components/operations/ReceiptsSection";
import { ToolsSection } from "@/components/operations/ToolsSection";
import { PublishPanel } from "@/components/PublishPanel";
import { ApiError, errorText, type ReceiptRow } from "@/lib/api";
import type { LineView, PlanView } from "@/lib/inventory/view";
import { changeText, totals } from "@/lib/kpis";
import { percentChange } from "@/lib/report/wide";

const calls = vi.hoisted(() => ({
  me: vi.fn(), kpis: vi.fn(), connections: vi.fn(), runs: vi.fn(), disputes: vi.fn(), access: vi.fn(), social: vi.fn(), searchQueries: vi.fn(), storeDeliveries: vi.fn(), tools: vi.fn(),
}));
const server = vi.hoisted(() => ({ accountAction: vi.fn(), loadPlanAction: vi.fn(), loadOrdersAction: vi.fn() }));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...calls } };
});
vi.mock("@/app/account-actions", () => ({ accountAction: server.accountAction }));
vi.mock("@/app/inventory/actions", () => server);
vi.mock("next/link", () => ({ default: (props: React.AnchorHTMLAttributes<HTMLAnchorElement>) => <a {...props} /> }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
globalThis.ResizeObserver ??= class {
  observe() {}
  unobserve() {}
  disconnect() {}
};

let root: Root;
let box: HTMLDivElement;

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.localStorage.setItem("apiKey", "test-key-0000000");
  for (const mock of [...Object.values(calls), ...Object.values(server)]) mock.mockReset();
  calls.me.mockResolvedValue({ role: "admin", account: "Test account", slug: "test", downloads: true, reports_from: null });
  server.accountAction.mockResolvedValue({ state: "ok", role: "admin", downloads: true });
  calls.connections.mockResolvedValue({ connections: [] });
  calls.runs.mockResolvedValue({ runs: [] });
  calls.disputes.mockResolvedValue(desk());
  calls.searchQueries.mockResolvedValue({ top: [], like: [] });
  calls.storeDeliveries.mockResolvedValue({ deliveries: [] });
  box = document.body.appendChild(document.createElement("div"));
  root = createRoot(box);
});

afterEach(async () => {
  await act(async () => root.unmount());
  box.remove();
});

const settle = () => act(async () => new Promise((done) => setTimeout(done, 0)));
async function show(node: React.ReactNode) {
  await act(async () => root.render(node));
  await settle();
  await settle();
}
const text = () => box.textContent ?? "";
const desk = (more: Record<string, unknown> = {}) => ({ queue: [], left: [], others: [], stats: { total: 0, win_rate_pct: null, at_stake: {} }, evidence: {}, stores: [], ...more });
const LEFT = { connection_id: "s1", store: "shop.myshopify.com", dispute_id: "d1", order_id: "900", order_name: "#1001", amount: 8400, currency: "USD", evidence_due_by: "2027-01-03T12:00:00Z", bucket: "DUE_SOON" };

describe("a figure that moved by under half a percent", () => {
  it("is not called unchanged, on the cards or in the exports", () => {
    expect(changeText(4505, 4497, "November 2026")).toBe("Up 0.2% on November 2026");
    expect(changeText(99_700, 100_000, 7)).toBe("Down 0.3% on the 7 days before");
    expect(changeText(1_000_001, 1_000_000, 7)).toBe("Up less than 0.1% on the 7 days before");
    expect(changeText(4497, 4497, 7)).toBe("No change on the 7 days before");
    expect(percentChange(4505n, 4497n)).toBe("up 0.2%");
    expect(percentChange(999_999n, 1_000_000n)).toBe("down less than 0.1%");
    expect(percentChange(4497n, 4497n)).toBe("no change");
  });

  it("is told apart for an average a day too, whose card is a whole number", () => {
    const days = (values: number[]) => values.map((value, i) => ({ observed_on: `2026-12-0${i + 1}`, metric_key: "customers", value_numeric: value, currency: null }));
    const now = totals(days([10, 10, 11])).customers, before = totals(days([10, 10, 10])).customers;
    expect([now.value, before.value]).toEqual([10, 10]);
    expect(changeText(now.exact ?? now.value, before.exact ?? before.value, 3)).toBe("Up 3% on the 3 days before");
  });
});

describe("the receipts file's totals", () => {
  const row = (status: string, total: string): ReceiptRow =>
    ({ id: total, name: "r.png", source: "upload", fields: { TOTAL: { amount: total } }, problems: [], status, filed_path: null, filed_link: null, filing_problem: null, vendor: null,
       receipt_date: null, currency: "USD", readable: true, created_at: "2026-12-31T00:00:00+00:00" }) as unknown as ReceiptRow;

  it("leave out what still needs a look, and say what was left out", () => {
    const lines = receiptsCsv([row("ok", "10.00"), row("confirmed", "5.00"), row("needs_review", "1068.47")]).trimEnd().split("\r\n");
    expect(lines).toContain("total,,,USD,0.00,0.00,0.00,15.00,,,");
    expect(lines).toContain("not in total,,,USD,0.00,0.00,0.00,1068.47,Needs a look,,");
    expect(lines.filter((l) => l.startsWith("total,"))).toHaveLength(1);
  });
});

describe("a saved file that could not be read", () => {
  it("is said in the sentence given, whatever letter the file's name starts with", () => {
    const words = "receipt-0412.png could not be read. Type its figures with Correct, or remove it.";
    expect(errorText(new ApiError(424, words), "unreached")).toBe(words);
  });
});

describe("a plan a cancelled order has made wrong", () => {
  const line = (over: Partial<LineView>): LineView => ({
    variantId: "v1", name: "Studio Tee", sku: "TEE-1", supplier: "Acme Goods", status: "ok", stockReadOn: "2026-12-30", available: 0, incoming: 0, velocity: 2, velocitySd: 0,
    countedDays: 20, outDays: 8, unknownDays: 0, windowDays: 28, trendRatio: null, revenue: "USD 1,000.00", coverDays: 0, forecastCoverDays: 0, stockoutDate: "2026-12-30", leadTimeDays: 9,
    safetyStock: 0, reorderPoint: 18, needsReorder: false, suggestedQty: 0, orderedSince: 0, receivedSince: 0, openSince: 0, revenueValue: 0, abcClass: "A", label: "best_seller",
    shortage: "out_of_stock", inboundSource: "none", inboundExpectedOn: null, inboundLate: false, inboundCancelled: 408, ...over,
  });
  const plan: PlanView = { tenantName: "Alpha", asOf: "2026-12-30", summary: { variants: 1, shortages: 1, toReorder: 0, bestSellers: 1, rising: 0, slowMovers: 0 }, lines: [line({})], alerts: [], orders: [], promos: [] };

  it("does not say nothing needs ordering", async () => {
    server.loadPlanAction.mockResolvedValue({ ok: true, plan });
    server.loadOrdersAction.mockResolvedValue({ ok: true, orders: [] });
    await show(createElement(InventoryPanel));
    expect(text()).not.toContain("Nothing needs ordering");
    expect(box.querySelector("section[aria-labelledby=orders]")?.textContent).toContain("Recalculate the plan to see what needs ordering.");
    const card = [...box.querySelectorAll(".card")].find((c) => c.querySelector(".card-label")?.textContent === "To reorder");
    expect(card?.textContent).toContain("counted before the cancelled order");
  });
});

describe("a key that may not see the earlier months", () => {
  it("is told where its figures start, not that none are stored", async () => {
    calls.me.mockResolvedValue({ role: "viewer", account: "Test account", slug: "test", downloads: true, reports_from: "2026-12" });
    server.accountAction.mockResolvedValue({ state: "ok", role: "viewer", downloads: true, reportsFrom: "2026-12" });
    const points = Array.from({ length: 30 }, (_, i) => ({ observed_on: `2026-12-${String(i + 1).padStart(2, "0")}`, metric_key: "orders", value_numeric: 3, currency: null }));
    calls.kpis.mockResolvedValue({ window_days: 30, metrics: [], catalog: {}, today: "2026-12-30", last_synced_at: null, earlier_points: [], points, history_from: "2026-12-01", store_from: "2026-12-01",
      read_to: "2026-12-30", disconnected: [] });
    await show(createElement(Dashboard));
    expect(text()).not.toContain("No earlier figures are stored");
    expect(text()).toContain("This key's figures start on 1 December 2026, so no earlier days are drawn behind these.");
  });
});

describe("open disputes of a store that is disconnected", () => {
  it("are named before the store is disconnected", async () => {
    calls.access.mockResolvedValue({ keys: [], connections: [], clients: [], stores: [{ id: "s1", shop: "shop.myshopify.com", name: null, sign_in: null }], can_connect_store: true, can_add_client: false });
    calls.disputes.mockResolvedValue(desk({ queue: [{ connection_id: "s1", evidence_due_by: "2027-01-05T12:00:00Z" }, { connection_id: "s1", evidence_due_by: "2027-01-03T12:00:00Z" },
      { connection_id: "other", evidence_due_by: "2027-01-02T12:00:00Z" }] }));
    await show(createElement(AccessPanel));
    expect(text()).toContain("2 payment disputes of this store still wait for evidence, the first by Jan 3. They leave the dispute queue, so answer them in the Shopify admin.");
  });

  it("are still listed on Operations and counted on the dashboard until their date", async () => {
    calls.disputes.mockResolvedValue(desk({ left: [LEFT] }));
    await show(createElement(DisputesSection, { canRun: true }));
    expect(box.querySelector('[aria-label="Still due from a disconnected store"]')?.textContent).toContain("$84.00, order #1001");
    expect(text()).toContain("shop.myshopify.com. Evidence due Jan 3.");
    await show(createElement(DisputesDue, { apiKey: "test-key-0000000" }));
    expect(text()).toContain("1 payment dispute needs evidence now, the first by Jan 3.");
  });
});

describe("disconnecting a Facebook Page", () => {
  it("says that the comments waiting for an answer leave the queue", async () => {
    calls.tools.mockResolvedValue({ tools: [{ tool: "meta_page", label: "Facebook Page", does: "answers comments", fields: [], connected: { account: "Shop" } }] });
    await show(createElement(ToolsSection));
    expect(text()).toContain("Comments still waiting for an answer leave the queue, and come back if the same Page is connected again.");
  });
});

describe("an account whose sign-in the network has ended", () => {
  it("says so beside the account", async () => {
    const words = "Pinterest no longer accepts this sign-in: connect the account again";
    calls.social.mockResolvedValue({ can_connect: true, networks: {}, posts: [], accounts: [{ id: "a1", network: "pinterest", account: "b1", connected: true, problem: words }] });
    await show(createElement(PublishPanel));
    expect(box.querySelector('ul[aria-label="Accounts"]')?.textContent).toContain(words);
  });
});
