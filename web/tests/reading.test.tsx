// @vitest-environment jsdom
/**
 * What a person reads from the pages on an ordinary day: a month that is only partly there, a month before anything, what is on order, an order's number and its
 * quantities, and who may open Access. The server is a stand-in.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import Dashboard from "@/app/page";
import { POST } from "@/app/api/calls/[name]/route";
import { AccessLink } from "@/components/AccessLink";
import { AccessPanel } from "@/components/AccessPanel";
import { InventoryPanel } from "@/components/InventoryPanel";
import { PurchaseOrders } from "@/components/PurchaseOrders";
import { ApiError, type KpiPoint, type KpiResponse } from "@/lib/api";
import { useAccount } from "@/lib/account";
import { isPdf, previewOf } from "@/lib/esign";
import { firstDayStored, syncReach } from "@/lib/history";
import type { OrderView } from "@/lib/inventory/orders";
import type { LineView, PlanView } from "@/lib/inventory/view";
import { SyncButton } from "@/components/SyncButton";
import { compareMonth } from "@/lib/kpis";
import { compareMonths, unfinishedMonth, type DailyRow } from "@/lib/report/data";
import { initialReportsState, keyMark, reportsReducer } from "@/lib/report/reports-state";

const server = vi.hoisted(() => ({ me: vi.fn(), kpis: vi.fn(), connections: vi.fn(), runs: vi.fn(), access: vi.fn(), syncNow: vi.fn() }));
const actions = vi.hoisted(() => ({
  accountAction: vi.fn(), loadPlanAction: vi.fn(), loadOrdersAction: vi.fn(), createOrderAction: vi.fn(), moveOrderAction: vi.fn(), receiveOrderAction: vi.fn(),
  setExpectedDateAction: vi.fn(), addPromoAction: vi.fn(), removePromoAction: vi.fn(), exportPurchaseOrdersAction: vi.fn(), exportOrderAction: vi.fn(),
  recalculatePlanAction: vi.fn(), downloadWorkbookAction: vi.fn(), editOrderAction: vi.fn(),
}));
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

const point = (day: string, value: number): KpiPoint => ({ observed_on: day, metric_key: "orders", value_numeric: value, currency: null });
const days = (month: string, from: number, to: number) => Array.from({ length: to - from + 1 }, (_, i) => point(`${month}-${String(from + i).padStart(2, "0")}`, 1));
/** Figures that begin on 2 September 2026, read on 30 December. */
const kpis = (points: KpiPoint[], earlier: KpiPoint[] = []): KpiResponse => ({ window_days: 30, metrics: ["orders"], today: "2026-12-30", last_synced_at: null, points, earlier_points: earlier, history_from: "2026-09-02" });

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  for (const mock of [...Object.values(server), ...Object.values(actions)]) mock.mockReset();
  server.me.mockResolvedValue({ role: "admin", account: "Alpha Outfitters", slug: "alpha" });
  server.connections.mockResolvedValue({ connections: [{ id: "c1", platform: "shopify", external_account: "shop.example", display_name: "Main shop", status: "active", token_expires_at: null }] });
  server.runs.mockResolvedValue({ runs: [] });
  server.syncNow.mockResolvedValue({ accepted: true });
  actions.accountAction.mockResolvedValue({ state: "ok", role: "admin" });
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  document.getElementById("announcer")?.remove();
});

const settle = () => act(async () => undefined);
const mount = async (node: React.ReactNode) => {
  await act(async () => root.render(node));
  await settle();
};
const named = (name: string) => [...host.querySelectorAll("button")].find((b) => (b.getAttribute("aria-label") ?? b.textContent) === name);
const press = async (name: string) => {
  expect(named(name), name).toBeDefined();
  await act(async () => named(name)?.click());
  await settle();
};
const put = async (field: HTMLInputElement | HTMLSelectElement, value: string) => {
  const proto = field instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
  await act(async () => {
    Object.getOwnPropertyDescriptor(proto, "value")?.set?.call(field, value);
    field.dispatchEvent(new Event(field instanceof HTMLSelectElement ? "change" : "input", { bubbles: true }));
  });
  await settle();
};
const monthBox = () => [...host.querySelectorAll("label")].find((l) => l.textContent?.startsWith("Month"))?.querySelector("select") as HTMLSelectElement;
const text = () => host.textContent ?? "";

describe("a month the stored figures begin in", () => {
  it("is compared only over the days both months have, and not at all when less than half is there", () => {
    const answer = compareMonth(days("2026-10", 1, 31), days("2026-09", 2, 30), "2026-10", "2026-12-30", "2026-09-02");
    expect([answer?.from, answer?.through, answer?.current.orders.value, answer?.previous.orders.value]).toEqual([2, 30, 29, 29]);
    expect(compareMonth(days("2026-10", 1, 31), days("2026-09", 20, 30), "2026-10", "2026-12-30", "2026-09-20")).toBeNull();
    // figures that go back further leave whole months
    expect(compareMonth(days("2026-10", 1, 31), days("2026-09", 2, 30), "2026-10", "2026-12-30", "2026-08-01")?.through).toBeNull();
    expect([firstDayStored("2026-09", "2026-09-02"), firstDayStored("2026-10", "2026-09-02"), syncReach("2026-12", "2026-12-30"), syncReach("2026-08", "2026-12-30")]).toEqual([2, 1, 30, 90]);
  });

  it("makes no change across a store that began after the whole of the earlier month, and says why as the portal does", async () => {
    expect(compareMonth(days("2026-11", 1, 30), days("2026-10", 1, 31), "2026-11", "2026-12-30", "2026-11-04")).toBeNull();
    // a store that began after both months is in neither, so the two still compare
    expect(compareMonth(days("2026-10", 1, 31), days("2026-09", 2, 30), "2026-10", "2026-12-30", "2026-11-04")).not.toBeNull();
    server.kpis.mockImplementation(async (_days: number, _connection?: string, month?: string) => ({
      ...(month === "2026-11" ? kpis(days("2026-11", 1, 30), days("2026-10", 1, 31)) : kpis(days("2026-12", 23, 30))),
      store_from: "2026-11-04",
    }));
    await mount(<Dashboard />);
    await put(monthBox(), "2026-11");
    expect(text()).toContain("No change is shown for November 2026: an account reporting these figures was not read for all of October 2026. The store's figures begin on 4 November 2026.");
    expect(text()).not.toContain("on October 2026");
  });

  it("names the store that begins late, and the one that stopped being read, when there is more than one", async () => {
    server.kpis.mockImplementation(async (_days: number, _connection?: string, month?: string) => ({
      ...(month === "2026-11" ? kpis(days("2026-11", 1, 30), days("2026-10", 1, 31)) : kpis(days("2026-12", 1, 30), days("2026-11", 3, 30))),
      store_from: "2026-11-03",
      store_from_names: ["R35 Shop"],
      read_to: month === "2026-12" ? "2026-12-20" : null,
      read_to_names: month === "2026-12" ? ["Main shop", "R35 Shop"] : [],
    }));
    await mount(<Dashboard />);
    await put(monthBox(), "2026-11");
    expect(text()).toContain("No change is shown for November 2026: R35 Shop was not read for all of October 2026. The figures of R35 Shop begin on 3 November 2026.");
    await put(monthBox(), "2026-12");
    expect(text()).toContain("The figures of R35 Shop begin on 3 November 2026. Main shop and R35 Shop have not been read in full from 20 December 2026 on.");
  });

  it("is said the same way in the report", () => {
    const row = (date: string): DailyRow => ({ date, metricKey: "orders", label: "Orders", unit: "count", currency: null, value: 1n });
    const october = days("2026-10", 1, 31).map((p) => row(p.observed_on));
    const september = days("2026-09", 2, 30).map((p) => row(p.observed_on));
    const comparison = compareMonths("2026-10", october, september, "2026-12-30", "2026-09-02");
    expect(comparison).toMatchObject({ against: "2 to 30 September, when the stored figures begin", days: "2 to 30 October", why: "history" });
    expect([comparison?.current[0]?.total, comparison?.previous[0]?.total]).toEqual([29n, 29n]);
    expect(unfinishedMonth("2026-12", [row("2026-12-30")], "2026-12-30", "2026-12-05")?.note).toBe("5 to 30 December, today not complete");
  });

  it("is named by its days on the dashboard, and the month after says what it is compared over", async () => {
    server.kpis.mockImplementation(async (_days: number, _connection?: string, month?: string) =>
      month === "2026-10" ? kpis(days("2026-10", 1, 31), days("2026-09", 2, 30)) : month === "2026-09" ? kpis(days("2026-09", 2, 30)) : kpis(days("2026-12", 23, 30)),
    );
    await mount(<Dashboard />);
    await put(monthBox(), "2026-10");
    expect(text()).toContain("Each change compares 2 to 30 October with 2 to 30 September. The stored figures begin on 2 September 2026.");
    expect(text()).toContain("2 to 30 October: 29, no change on 2 to 30 September");
    await put(monthBox(), "2026-09");
    expect(text()).toContain("September 2026 holds 2 to 30 September only: the stored figures begin on 2 September 2026.");
  });
});

describe("the first screen and a store that serves less far back", () => {
  it("sends an admin of an account with no store to where one is connected", async () => {
    server.connections.mockResolvedValue({ connections: [] });
    server.kpis.mockResolvedValue({ ...kpis([]), history_from: null });
    await mount(<Dashboard />);
    const link = [...host.querySelectorAll("a")].find((a) => a.textContent === "Connect a store");
    expect(link?.getAttribute("href")).toBe("/access");
  });

  it("does not tell a viewer with no figures to run a sync", async () => {
    server.me.mockResolvedValue({ role: "viewer", account: "Alpha Outfitters", slug: "alpha" });
    actions.accountAction.mockResolvedValue({ state: "ok", role: "viewer" });
    server.kpis.mockResolvedValue({ ...kpis([]), history_from: null });
    await mount(<Dashboard />);
    expect(text()).toContain("Ask your agency when the figures will be there, or widen the range.");
    expect(text()).not.toContain("Run a sync, or widen the range.");
  });

  it("says that earlier days were left as they were", async () => {
    vi.useFakeTimers();
    try {
      server.syncNow.mockResolvedValue({ accepted: true, queued_at: "2026-12-30T00:00:00Z", limited_to_days: 60 });
      server.runs.mockResolvedValue({ runs: [{ id: "r1", status: "succeeded", started_at: "2026-12-30T00:00:01Z" }] });
      await act(async () => root.render(<SyncButton targets={[{ id: "c1", name: "Main shop" }]} days={90} onFinished={() => undefined} />));
      await act(async () => named("Sync now")?.click());
      await act(async () => vi.advanceTimersByTimeAsync(2000));
      expect(text()).toContain("Updated just now. Main shop only gives the last 60 days, so earlier days were left as they were.");
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("a month before anything is stored", () => {
  it("says when the figures begin, offers that month, and a sync asks for the month chosen", async () => {
    server.kpis.mockImplementation(async (_days: number, _connection?: string, month?: string) => (month === "2026-08" ? kpis([]) : kpis(days("2026-09", 2, 30))));
    await mount(<Dashboard />);
    await put(monthBox(), "2026-08");
    expect(text()).toContain("The stored figures begin on 2 September 2026, so there is nothing for August 2026.");
    expect(text()).not.toContain("Run a sync, or widen the range.");
    await press("Show September 2026");
    expect(monthBox().value).toBe("2026-09");
    // the sync reaches back as far as the chosen month starts, or as far as it can, never the last button's 7 days
    await press("Sync now");
    expect(server.syncNow.mock.calls[0]?.[1]).toBe(syncReach("2026-09", "2026-12-30"));
    expect(server.syncNow.mock.calls[0]?.[1]).toBe(90);
  });

  it("says what a sync still reads of a month it cannot reach the start of, for the store and for a platform connected later", async () => {
    // read on 30 December, a sync reaches back to 2 October
    const spend = (day: string): KpiPoint => ({ observed_on: day, metric_key: "ad_spend", value_numeric: 4100, currency: "USD" });
    const catalog = { ad_spend: { label: "Ad spend", unit: "minor_currency", kind: "delta" } };
    const late = [{ metric_key: "ad_spend", label: "Ad spend", first: "2026-10-31", accounts: ["Acme ads"] }];
    server.kpis.mockImplementation(async (_days: number, _connection?: string, month?: string) =>
      month === "2026-10" ? { ...kpis([...days("2026-10", 1, 31), spend("2026-10-31")], days("2026-09", 2, 30)), catalog, late } : kpis(days("2026-12", 23, 30)),
    );
    await mount(<Dashboard />);
    await put(monthBox(), "2026-10");
    expect(text()).toContain("Ad spend is not whole before 31 October 2026: Acme ads is read from that day. Sync now reads this month from 2 October 2026, the furthest back it reaches.");
    server.kpis.mockResolvedValue({ ...kpis(days("2026-10", 20, 31)), history_from: "2026-10-20" });
    await press("30 days");
    await put(monthBox(), "2026-10");
    expect(text()).toContain("October 2026 holds 20 to 31 October only: the stored figures begin on 20 October 2026. Sync now reads this month from 2 October 2026");
  });

  it("a visitor with no key is told where the syncs will show, not that there were none", async () => {
    window.localStorage.clear();
    await mount(<Dashboard />);
    expect(text()).toContain("Your sync log appears once you add your key.");
    expect(host.querySelector<HTMLElement>('[aria-label="Sync log, scrollable"]')?.hidden).toBe(true);
  });
});

const line: LineView = {
  variantId: "v1", name: "Twill Cap", sku: "CAP-NVY", supplier: "Pacific Goods", status: "ok", stockReadOn: "2026-11-24", available: 10, incoming: 104, velocity: 2, velocitySd: 0,
  countedDays: 20, outDays: 8, unknownDays: 0, windowDays: 28, trendRatio: null, revenue: "USD 1,000.00", coverDays: 5, forecastCoverDays: 5, stockoutDate: "2026-11-29", leadTimeDays: 9,
  safetyStock: 0, reorderPoint: 18, needsReorder: true, suggestedQty: 0, orderedSince: 204, receivedSince: 100, openSince: 104, revenueValue: 0, abcClass: "A", label: "best_seller",
  shortage: "cover_below_lead_time", inboundSource: "orders", inboundExpectedOn: null, inboundLate: false,
};
const PLAN: PlanView = { tenantName: "Alpha Outfitters", asOf: "2026-11-24", summary: { variants: 1, shortages: 1, toReorder: 1, bestSellers: 1, rising: 0, slowMovers: 0 }, lines: [line], alerts: [], orders: [], promos: [] };

describe("a part receipt", () => {
  it("gives one amount on order and one received, the same in both columns", async () => {
    actions.loadPlanAction.mockResolvedValue({ ok: true, plan: PLAN });
    actions.loadOrdersAction.mockResolvedValue({ ok: true, orders: [] });
    await mount(<InventoryPanel />);
    expect(text()).toContain("+104 still on order100 received since the plan");
    expect(text()).toContain("none, 104 on order and 100 received");
    expect(text()).not.toContain("204");
  });
});

const DRAFT = {
  id: "3f9a2c1b-0000-4000-8000-000000000001", supplier: "Borealis", status: "draft", currency: "USD", leadTimeDays: 9, planAsOf: "2026-11-24", orderedOn: null, expectedOn: null, confirmedOn: null,
  shippedOn: null, closedOn: null, note: null, createdBy: "admin", openUnits: 209, total: null, linesWithoutCost: 0, late: false, nextStatuses: ["ordered", "cancelled"], canReceive: false,
  lines: [
    { id: 7, sku: "SOCK", description: "Wool Sock", ordered: 204, received: 0, open: 204, overReceived: false },
    { id: 8, sku: "HAT", description: "Felt Hat", ordered: 5, received: 0, open: 5, overReceived: false },
  ],
} as unknown as OrderView;

describe("a draft order", () => {
  const show = (onExport: (id: string, format: string) => void = () => undefined) =>
    mount(<PurchaseOrders apiKey="aah_admin_key_1" ready writer reloadToken={0} setError={() => undefined} setNotice={() => undefined} onOrders={() => undefined} onChanged={() => undefined} onExport={onExport} />);
  const box = (name: string) => host.querySelector<HTMLInputElement>(`[aria-label="${name}"]`) as HTMLInputElement;

  it("has a number, takes a new quantity and drops a line, and is not placed with a quantity that was not saved", async () => {
    actions.loadOrdersAction.mockResolvedValue({ ok: true, orders: [DRAFT] });
    actions.editOrderAction.mockResolvedValue({ ok: true, orders: [DRAFT] });
    await show();
    expect(text()).toContain("Order PO-3F9A2C1B.");
    await put(box("Quantity of SOCK to order"), "250");
    await press("Place order");
    expect(text()).toContain("Save the quantities first, or put them back.");
    expect(actions.moveOrderAction).not.toHaveBeenCalled();
    await press("Save quantities");
    expect(actions.editOrderAction).toHaveBeenLastCalledWith({ apiKey: "aah_admin_key_1", orderId: DRAFT.id, lines: [{ lineId: 7, quantity: 250, seen: 204 }] });
    // a quantity typed and not saved outlives the removal of another line, which is asked about first
    await put(box("Quantity of SOCK to order"), "300");
    await press("Remove HAT from the draft");
    expect(actions.editOrderAction).toHaveBeenCalledTimes(1);
    await press("Keep the line");
    expect(document.activeElement?.getAttribute("aria-label")).toBe("Remove HAT from the draft");
    await press("Remove HAT from the draft");
    await press("Yes, remove it");
    expect(box("Quantity of SOCK to order").value).toBe("300");
    expect(actions.editOrderAction).toHaveBeenLastCalledWith({ apiKey: "aah_admin_key_1", orderId: DRAFT.id, lines: [{ lineId: 8, quantity: 0, seen: 5 }] });
    await put(box("Quantity of SOCK to order"), "2.5");
    await press("Save quantities");
    expect(box("Quantity of SOCK to order").getAttribute("aria-invalid")).toBe("true");
    expect(actions.editOrderAction).toHaveBeenCalledTimes(2);
  });

  it("takes the refusal back once the quantity is typed as it was", async () => {
    actions.loadOrdersAction.mockResolvedValue({ ok: true, orders: [DRAFT] });
    await show();
    await put(box("Quantity of SOCK to order"), "250");
    await press("Place order");
    await put(box("Quantity of SOCK to order"), "204");
    expect(text()).not.toContain("Save the quantities first");
  });

  it("checks the receipt again at Yes, with what the box holds by then", async () => {
    actions.loadOrdersAction.mockResolvedValue({ ok: true, orders: [{ ...DRAFT, status: "ordered", canReceive: true } as unknown as OrderView] });
    await show();
    await put(box("Received for SOCK"), "2");
    await press("Record receipt");
    await put(box("Received for SOCK"), "900");
    const yes = [...host.querySelectorAll("button")].find((b) => b.textContent?.startsWith("Yes")) as HTMLButtonElement;
    await act(async () => yes.click());
    await settle();
    expect(actions.receiveOrderAction).not.toHaveBeenCalled();
    expect(text()).toContain("so 900 is too many");
  });

  it("saves on Enter, and gives no file of a quantity that was not saved", async () => {
    actions.loadOrdersAction.mockResolvedValue({ ok: true, orders: [DRAFT] });
    actions.editOrderAction.mockResolvedValue({ ok: true, orders: [DRAFT] });
    const exported = vi.fn();
    await show(exported);
    await put(box("Quantity of SOCK to order"), "250");
    const csv = [...host.querySelectorAll("button")].find((b) => b.getAttribute("aria-label")?.endsWith(": CSV")) as HTMLButtonElement;
    await act(async () => csv.click());
    expect(exported).not.toHaveBeenCalled();
    expect(text()).toContain("Save the quantities first, or put them back.");
    await act(async () => {
      box("Quantity of SOCK to order").dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    });
    await settle();
    expect(actions.editOrderAction).toHaveBeenLastCalledWith({ apiKey: "aah_admin_key_1", orderId: DRAFT.id, lines: [{ lineId: 7, quantity: 250, seen: 204 }] });
  });

  it("says when a finished order ended, and that nothing on a cancelled one is still coming", async () => {
    const ended = (status: string, orderedOn: string | null) => ({ ...DRAFT, id: status === "received" ? DRAFT.id : "7b000000-0000-4000-8000-000000000002", status, orderedOn, expectedOn: "2027-01-29", closedOn: "2026-12-30", nextStatuses: [] });
    actions.loadOrdersAction.mockResolvedValue({ ok: true, orders: [ended("received", "2026-12-26"), ended("cancelled", "2026-12-30")] });
    await show();
    const cards = [...host.querySelectorAll('[data-testid^="order-"]')].map((c) => c.textContent ?? "");
    expect(cards[0]).toContain("Ordered 2026-12-26. Received 2026-12-30");
    expect(cards[1]).toContain("Ordered 2026-12-30. Cancelled 2026-12-30");
    expect(cards.join(" ")).not.toContain("expected");
    expect([...host.querySelectorAll('[data-testid^="order-7b"] th')].map((th) => th.textContent)).toContain("Not coming");
  });

  it("is reached by the server under its own name", async () => {
    const answer = await POST(new Request("http://hub.test/api/calls/editOrder", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" }), { params: Promise.resolve({ name: "editOrder" }) });
    expect(answer.status).toBe(200);
  });
});

function Signs({ role }: { role: string }) {
  useAccount(role, check);
  return <AccessLink />;
}
const check = async (key: string) => ({ state: "ok" as const, role: key });

describe("the Access page", () => {
  it("is linked for an admin key and not for a viewer's or an operator's", async () => {
    for (const [role, linked] of [["viewer", false], ["admin", true], ["operator", false]] as const) {
      await mount(<Signs role={role} />);
      expect(host.querySelector('a[href="/access"]') !== null, role).toBe(linked);
    }
  });

  it("tells a viewer why, with no Try again that could not work", async () => {
    server.me.mockResolvedValue({ role: "viewer", account: "Alpha Outfitters", slug: "alpha" });
    server.access.mockRejectedValue(new ApiError(403, "no"));
    await mount(<AccessPanel />);
    expect(text()).toContain("Only an admin key manages access. Sign in with one.");
    expect(named("Try again")).toBeUndefined();
  });
});

describe("a document to sign", () => {
  const bytes = (s: string) => new TextEncoder().encode(s);
  it("is shown as text, as PDF pages, or left as a download, by what it holds", () => {
    expect(previewOf(bytes("the terms\n"))).toEqual({ kind: "text", text: "the terms\n", cut: false });
    expect(previewOf(bytes("%PDF-1.7 ..."))).toEqual({ kind: "pdf" });
    expect(previewOf(new Uint8Array([0x50, 0x4b, 3, 4, 0, 0]))).toEqual({ kind: "other" });
    expect(previewOf(new Uint8Array([0xff, 0xfe, 0x80]))).toEqual({ kind: "other" });
    expect([isPdf(bytes("%PDF-1.4")), isPdf(bytes("<svg onload=alert(1)>"))]).toEqual([true, false]);
  });
});

describe("an attached document", () => {
  const attachment = { objectKey: "tenants/a/file.csv", filename: "private costs.csv" };
  const restored = (attachmentOf?: string) => reportsReducer(initialReportsState(), { type: "restore", saved: { month: "2026-11", format: "csv", includeSummary: false, attachment, attachmentOf } });
  const held = (key: string | null, mark?: string) => "attachment" in reportsReducer(restored(mark), { type: "tenantKey", key });

  it("comes back only to the key it was uploaded under, wherever the sign out or the change was made", () => {
    const uploaded = reportsReducer({ ...initialReportsState(), tenantKey: "aah_alpha_key" }, { type: "attachment", attachment });
    expect(uploaded.attachmentOf).toBe(keyMark("aah_alpha_key"));
    // the key is not kept in the mark
    expect(keyMark("aah_alpha_key")).not.toContain("alpha");
    expect(held("aah_alpha_key", uploaded.attachmentOf)).toBe(true);
    expect(held("aah_bravo_key", uploaded.attachmentOf)).toBe(false);
    expect(held(null, uploaded.attachmentOf)).toBe(false);
    expect(held("aah_alpha_key", undefined)).toBe(false);
  });
});
