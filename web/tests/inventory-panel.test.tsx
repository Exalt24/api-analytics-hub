// @vitest-environment jsdom
/**
 * The Inventory page as a person meets it: what a viewer is offered, a press that cannot be taken back asking first, one change at a time, a lost answer,
 * a slow server, the promotions that were entered, what is on the way to a short variant, and a refused field named beside itself. The calls to the server are stand-ins.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { InventoryPanel } from "@/components/InventoryPanel";
import type { OrderView } from "@/lib/inventory/orders";
import type { LineView, PlanView } from "@/lib/inventory/view";

const server = vi.hoisted(() => ({
  accountAction: vi.fn(),
  loadPlanAction: vi.fn(),
  loadOrdersAction: vi.fn(),
  createOrderAction: vi.fn(),
  createShortOrderAction: vi.fn(),
  moveOrderAction: vi.fn(),
  receiveOrderAction: vi.fn(),
  correctReceiptAction: vi.fn(),
  setExpectedDateAction: vi.fn(),
  addPromoAction: vi.fn(),
  removePromoAction: vi.fn(),
  exportPurchaseOrdersAction: vi.fn(),
  exportOrderAction: vi.fn(),
  recalculatePlanAction: vi.fn(),
  downloadWorkbookAction: vi.fn(),
  editOrderAction: vi.fn(),
}));
vi.mock("@/app/inventory/actions", () => server);
vi.mock("@/app/account-actions", () => ({ accountAction: server.accountAction }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const line = (over: Partial<LineView>): LineView => ({
  variantId: "v1", name: "Studio Tee", sku: "TEE-1", supplier: "Acme Goods", status: "ok", stockReadOn: "2026-11-24", available: 10, incoming: 0, velocity: 2, velocitySd: 0,
  countedDays: 20, outDays: 8, unknownDays: 0, windowDays: 28, trendRatio: null, revenue: "USD 1,000.00", coverDays: 5, forecastCoverDays: 5, stockoutDate: "2026-11-29", leadTimeDays: 9,
  safetyStock: 0, reorderPoint: 18, needsReorder: true, suggestedQty: 60, orderedSince: 0, receivedSince: 0, openSince: 0, revenueValue: 0, abcClass: "A", label: "best_seller", shortage: "cover_below_lead_time", inboundSource: "none",
  inboundExpectedOn: null, inboundLate: false, ...over,
});

const PLAN: PlanView = {
  tenantName: "Alpha Outfitters",
  asOf: "2026-11-24",
  summary: { variants: 2, shortages: 2, toReorder: 1, bestSellers: 1, rising: 0, slowMovers: 0 },
  lines: [
    line({ incoming: 408, inboundSource: "orders", inboundExpectedOn: "2026-12-05" }),
    line({ variantId: "v2", name: "Wool Sock", sku: "SOCK", available: 0, incoming: 408, suggestedQty: 0, needsReorder: false, shortage: "out_of_stock", inboundSource: "shopify" }),
  ],
  alerts: [],
  orders: [{ supplier: "Acme Goods", leadTimeDays: 9, expectedOn: "2026-12-03", lines: [{ sku: "TEE-1", description: "Studio Tee", quantity: 60 }], total: null, linesWithoutCost: 1 }],
  promos: [{ id: "p1", name: "Studio Tee", sku: "TEE-1", startsOn: "2026-12-01", endsOn: "2026-12-07", factor: 1.5, note: "fixture" }],
};

const order = (over: Partial<OrderView>): OrderView => ({
  id: "o1", supplier: "Borealis", status: "ordered", currency: "USD", leadTimeDays: 9, planAsOf: "2026-11-24", orderedOn: "2026-11-24", expectedOn: "2026-12-03", confirmedOn: null,
  shippedOn: null, closedOn: null, note: null, createdBy: "admin", lines: [{ id: 1, sku: "SOCK", description: "Wool Sock", ordered: 100, received: 0, open: 100, overReceived: false }],
  openUnits: 100, total: null, linesWithoutCost: 0, late: false, nextStatuses: ["confirmed", "shipped", "cancelled"], canReceive: true, ...over,
} as OrderView);

let host: HTMLDivElement;
let root: Root;

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.localStorage.setItem("apiKey", "aah_stored_key_1");
  for (const mock of Object.values(server)) mock.mockReset();
  server.accountAction.mockResolvedValue({ state: "ok", role: "admin" });
  server.loadPlanAction.mockResolvedValue({ ok: true, plan: PLAN });
  server.loadOrdersAction.mockResolvedValue({ ok: true, orders: [order({})] });
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.useRealTimers();
});

const mount = async () => {
  await act(async () => root.render(<InventoryPanel />));
  await act(async () => undefined);
};
const buttons = () => [...host.querySelectorAll("button")];
const button = (name: string) => buttons().find((b) => (b.getAttribute("aria-label") ?? b.textContent) === name);
const press = async (name: string) => {
  const target = button(name);
  expect(target, name).toBeDefined();
  await act(async () => {
    target?.focus();
    target?.click();
  });
};
const fill = async (selector: string, value: string) =>
  act(async () => {
    const input = host.querySelector<HTMLInputElement>(selector);
    expect(input, selector).not.toBeNull();
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set?.call(input, value);
    input?.dispatchEvent(new Event("input", { bubbles: true }));
  });
const dialog = () => host.querySelector('[role="alertdialog"]');
const alerts = () => [...host.querySelectorAll('[role="alert"]')].map((a) => a.textContent);
const qty = 'input[aria-label="Received for SOCK"]';

describe("a viewer key with downloads off", () => {
  it("is not told it downloads", async () => {
    server.accountAction.mockResolvedValue({ state: "ok", role: "viewer", downloads: false });
    await mount();
    expect(host.textContent).toContain("A viewer key reads only;");
    expect(host.textContent).not.toContain("reads and downloads");
  });
});

describe("a viewer key", () => {
  it("is told its role and offered the downloads and no button that would be refused", async () => {
    server.accountAction.mockResolvedValue({ state: "ok", role: "viewer" });
    await mount();
    expect(host.textContent).toContain("Your role: viewer.");
    expect(host.textContent).toContain("A viewer key reads and downloads only");
    const names = buttons().map((b) => b.textContent);
    expect(names).toContain("CSV for Acme Goods");
    expect(names).toContain("Download workbook");
    for (const write of ["Create order for Acme Goods", "Mark confirmed", "Cancel order", "Record receipt", "Save date", "Save promotion", "Remove"]) expect(names).not.toContain(write);
    expect(host.querySelector(qty)).toBeNull();
    expect(host.textContent).toContain("Studio Tee (TEE-1), factor 1.5");
  });
});

describe("a variant an open order leaves slightly short", () => {
  const short = line({ suggestedQty: 0, orderedSince: 200, openSince: 200, slightlyShort: { by: 4, smallest: 60 } });
  const plan = { ...PLAN, lines: [short], orders: [] };
  const anyway = "Order 60 x Studio Tee anyway";

  it("says by how much and what the smallest order is, and orders it only when asked", async () => {
    server.loadPlanAction.mockResolvedValue({ ok: true, plan });
    server.createShortOrderAction.mockResolvedValue({ ok: true, orders: [order({ supplier: "Acme Goods", status: "draft" })] });
    await mount();
    expect(host.querySelector("section[aria-labelledby=exceptions] tbody td:nth-of-type(6)")?.textContent).toBe("none, 200 ordered since the plan: 4 short, smallest order 60");
    const drafts = host.querySelector("section[aria-labelledby=orders]")?.textContent;
    expect(drafts).toContain("Studio Tee is slightly short: 4 below the plan. The smallest order Acme Goods takes is 60.");
    expect(drafts).not.toContain("Nothing needs ordering");
    expect(server.createShortOrderAction).not.toHaveBeenCalled();
    await press(anyway);
    expect(server.createShortOrderAction).toHaveBeenCalledWith({ apiKey: "aah_stored_key_1", variantId: "v1", quantity: 60 });
  });

  it("offers it to nobody who only reads, and not beside a draft", async () => {
    server.loadPlanAction.mockResolvedValue({ ok: true, plan });
    server.loadOrdersAction.mockResolvedValue({ ok: true, orders: [order({ supplier: "Acme Goods", status: "draft" })] });
    await mount();
    expect(host.textContent).toContain("Studio Tee is slightly short");
    expect(button(anyway)).toBeUndefined();
    act(() => root.unmount());
    root = createRoot(host);
    server.accountAction.mockResolvedValue({ state: "ok", role: "viewer" });
    server.loadOrdersAction.mockResolvedValue({ ok: true, orders: [] });
    await mount();
    expect(host.textContent).toContain("Studio Tee is slightly short");
    expect(button(anyway)).toBeUndefined();
  });
});

describe("a store that was disconnected", () => {
  const empty = { ...PLAN, lines: [], orders: [], summary: { variants: 0, shortages: 0, toReorder: 0, bestSellers: 0, rising: 0, slowMovers: 0 } };

  it.each([
    ["disconnected", "The store is disconnected, so there is no stock to plan."],
    ["none", "No store is connected, so there is no stock to plan."],
  ] as const)("is said on an empty plan (%s), with no all clear beside it", async (noStore, words) => {
    server.loadPlanAction.mockResolvedValue({ ok: true, plan: { ...empty, noStore } });
    await mount();
    expect(host.textContent).toContain(words);
    expect(host.textContent).not.toContain("Nothing is short against its lead time.");
    expect(host.textContent).not.toContain("Nothing needs ordering from a supplier.");
  });

  it("sends only an admin to Access: the other roles are told who connects a store", async () => {
    const offered = () => [...host.querySelectorAll("a")].some((a) => a.textContent === "Connect a store");
    server.loadPlanAction.mockResolvedValue({ ok: true, plan: { ...empty, noStore: "disconnected" } });
    await mount();
    expect(offered()).toBe(true);
    act(() => root.unmount());
    root = createRoot(host);
    server.accountAction.mockResolvedValue({ state: "ok", role: "viewer" });
    await mount();
    expect(offered()).toBe(false);
    expect(host.textContent).toContain("so there is no stock to plan. An admin connects one.");
  });
});

describe("what the planner reads", () => {
  it("shows what is on the way to a short variant and warns when the stock is gone first", async () => {
    await mount();
    const rows = [...host.querySelectorAll("section[aria-labelledby=exceptions] tbody tr")].map((r) => [...r.querySelectorAll("th, td")].map((td) => td.textContent));
    expect(rows[0]?.[2]).toBe("+408 inbound, due 2026-12-05Runs out before it arrives");
    // already at nothing on hand: the goods on the way do not close the gap until they land
    expect(rows[1]?.[2]).toBe("+408 inboundOut of stock until it arrives");
    expect(rows[1]?.[6]).toBe("none, 408 on the way");
  });

  it("writes the days counted under the sold per day figure, not only in a tooltip", async () => {
    await mount();
    expect(host.querySelector("section[aria-labelledby=planning] .inv-basis")?.textContent).toBe("20 of 28 days counted; 8 out of stock, 0 assumed on sale");
  });

  it("offers no second order while the supplier has a draft", async () => {
    server.loadOrdersAction.mockResolvedValue({ ok: true, orders: [order({ supplier: "Acme Goods", status: "draft", nextStatuses: ["ordered", "cancelled"], canReceive: false })] });
    await mount();
    expect(button("Create order for Acme Goods")).toBeUndefined();
    expect(host.textContent).toContain("Acme Goods has a draft order under Purchase orders.");
  });

  it("lists the promotions entered and removes one", async () => {
    server.removePromoAction.mockResolvedValue({ ok: true });
    await mount();
    await press("Remove promotion: Studio Tee (TEE-1), factor 1.5, 2026-12-01 to 2026-12-07");
    expect(server.removePromoAction).toHaveBeenCalledWith({ apiKey: "aah_stored_key_1", promoId: "p1" });
    // on the notice, with Undo one Tab on: the top of the page is dozens of Shift+Tab presses from here
    expect([document.activeElement?.tagName, document.activeElement?.textContent]).toEqual(["DIV", "Promotion removed.UndoDismiss"]);
  });
});

describe("a receipt typed wrongly", () => {
  it("is taken back off its line, with the count the screen showed", async () => {
    const received = order({ status: "partly_received", nextStatuses: ["cancelled"], lines: [{ id: 1, sku: "SOCK", description: "Wool Sock", ordered: 100, received: 40, open: 60, overReceived: false, unitCost: null }] });
    server.loadOrdersAction.mockResolvedValue({ ok: true, orders: [received] });
    server.correctReceiptAction.mockResolvedValue({ ok: true, orders: [order({})] });
    await mount();
    await fill('input[name="back"]', "50");
    await press("Take back");
    expect(server.correctReceiptAction).not.toHaveBeenCalled();
    expect(alerts()).toContain("Take back from 1 to 40 of SOCK.");
    await fill('input[name="back"]', "40");
    await press("Take back");
    expect(server.correctReceiptAction).toHaveBeenCalledWith({ apiKey: "aah_stored_key_1", orderId: "o1", lineId: 1, quantity: 40, received: 40 });
  });
});

describe("a press that cannot be taken back asks first", () => {
  it.each([
    ["Mark confirmed", "Yes, mark confirmed", "cannot go back to ordered"],
    ["Mark shipped", "Yes, mark shipped", "can then no longer be cancelled"],
    ["Cancel order for Borealis", "Yes, cancel order", "It cannot be reopened."],
  ])("%s", async (start, yes, consequence) => {
    server.moveOrderAction.mockResolvedValue({ ok: true, orders: [order({})] });
    await mount();
    await press(start);
    expect(server.moveOrderAction).not.toHaveBeenCalled();
    const described = dialog()?.getAttribute("aria-describedby") ?? "";
    expect(host.querySelector(`[id="${described}"]`)?.textContent).toContain(consequence);
    await press(yes);
    expect(server.moveOrderAction).toHaveBeenCalledTimes(1);
    expect(document.activeElement?.tagName).toBe("H3");
  });

  it("puts the focus back on the button when the question is put away", async () => {
    await mount();
    await press("Cancel order for Borealis");
    await press("Keep order");
    expect(document.activeElement).toBe(button("Cancel order for Borealis"));
    await press("Mark shipped");
    await act(async () => {
      dialog()?.querySelector("button")?.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    });
    expect(dialog()).toBeNull();
    expect(document.activeElement).toBe(button("Mark shipped"));
  });

  it("asks the second question afresh, with the focus on the answer that changes nothing, when another step is pressed before the first is answered", async () => {
    await mount();
    const safe = () => dialog()?.querySelector("button");
    await press("Mark confirmed");
    await press("Mark shipped");
    expect(dialog()?.textContent).toContain("Mark this order shipped?");
    expect(document.activeElement).toBe(safe());
    await press("Cancel order for Borealis");
    expect(dialog()?.textContent).toContain("Cancel this order?");
    expect(document.activeElement).toBe(safe());
    await press("Keep order");
    expect(document.activeElement).toBe(button("Cancel order for Borealis"));
  });

  it("asks about the second line afresh when another Remove is pressed before the first is answered", async () => {
    const lines = [1, 2].map((id) => ({ id, sku: `SOCK-${id}`, description: "Wool Sock", ordered: 100, received: 0, open: 100, overReceived: false, unitCost: null }));
    server.loadOrdersAction.mockResolvedValue({ ok: true, orders: [order({ status: "draft", nextStatuses: ["ordered", "cancelled"], canReceive: false, lines })] });
    await mount();
    await press("Remove SOCK-1 from the draft");
    await press("Remove SOCK-2 from the draft");
    expect(dialog()?.textContent).toContain("Remove SOCK-2 from the draft?");
    expect(document.activeElement).toBe(dialog()?.querySelector("button"));
  });

  it("records a receipt once however often it is pressed", async () => {
    let answer: (v: unknown) => void = () => undefined;
    server.receiveOrderAction.mockImplementation(() => new Promise((resolve) => (answer = resolve)));
    await mount();
    await fill(qty, "40");
    await press("Record receipt");
    expect(dialog()?.textContent).toContain("Record 40 units as received?");
    await press("Yes, record receipt");
    const busy = button("Recording receipt");
    expect(busy?.getAttribute("aria-disabled")).toBe("true");
    await press("Recording receipt");
    expect(server.receiveOrderAction).toHaveBeenCalledTimes(1);
    await act(async () => answer({ ok: true, orders: [order({})] }));
    expect(host.querySelector<HTMLInputElement>(qty)?.value).toBe("");
  });

  it("unticks the one-time override once a receipt is recorded", async () => {
    server.receiveOrderAction.mockResolvedValue({ ok: true, orders: [order({})] });
    await mount();
    const tick = () => [...host.querySelectorAll("label")].find((l) => l.textContent?.includes("Accept more than ordered"))?.querySelector("input") as HTMLInputElement;
    await act(async () => tick().click());
    await fill(qty, "110");
    await press("Record receipt");
    await press("Yes, record receipt");
    expect(server.receiveOrderAction).toHaveBeenCalledTimes(1);
    expect(tick().checked).toBe(false);
  });

  it("after a lost answer reads the orders again, empties the boxes and says to check Received", async () => {
    server.receiveOrderAction.mockRejectedValue(new Error("socket hang up"));
    await mount();
    await fill(qty, "40");
    await press("Record receipt");
    await press("Yes, record receipt");
    expect(server.loadOrdersAction).toHaveBeenCalledTimes(2);
    expect(host.querySelector<HTMLInputElement>(qty)?.value).toBe("");
    expect(alerts()).toContain("No answer came back. Check the Received column before entering the receipt again.");
  });

  it("keeps what was typed when the server refuses the receipt", async () => {
    server.receiveOrderAction.mockResolvedValue({ ok: false, code: "conflict", message: "more than was ordered" });
    await mount();
    await fill(qty, "40");
    await press("Record receipt");
    await press("Yes, record receipt");
    expect(host.querySelector<HTMLInputElement>(qty)?.value).toBe("40");
    expect(button("Try again")).toBeUndefined();
  });
});

describe("a slow server", () => {
  it("shows the order being created, and gives up on an answer that never comes", async () => {
    server.createOrderAction.mockImplementation(() => new Promise(() => undefined));
    await mount();
    vi.useFakeTimers();
    await press("Create order for Acme Goods");
    expect(button("Creating order for Acme Goods")?.getAttribute("aria-disabled")).toBe("true");
    await press("Creating order for Acme Goods");
    expect(server.createOrderAction).toHaveBeenCalledTimes(1);
    await act(async () => vi.advanceTimersByTimeAsync(90_000));
    expect(alerts().join(" ")).toContain("No answer came back. Check Purchase orders before making the order again.");
    expect(button("Create order for Acme Goods")?.getAttribute("aria-disabled")).toBeNull();
  });

  it("stops waiting for the plan and offers to try again", async () => {
    server.loadPlanAction.mockImplementation(() => new Promise(() => undefined));
    vi.useFakeTimers();
    await act(async () => root.render(<InventoryPanel />));
    await act(async () => vi.advanceTimersByTimeAsync(90_000));
    expect(alerts().join(" ")).toContain("The server took too long to answer.");
    expect(button("Try again")).toBeDefined();
  });
});

describe("a refused field", () => {
  it("is named, marked, focused and offers no retry", async () => {
    await mount();
    await press("Save promotion");
    const from = host.querySelector<HTMLInputElement>('input[name="startsOn"]');
    expect(alerts()).toContain("From: Choose the start date.");
    expect(from?.getAttribute("aria-invalid")).toBe("true");
    expect(host.querySelector(`#${from?.getAttribute("aria-describedby")}`)?.textContent).toContain("From:");
    expect(document.activeElement).toBe(from);
    expect(button("Try again")).toBeUndefined();
    expect(server.addPromoAction).not.toHaveBeenCalled();
  });

  it("asks for a date filled in only in part to be finished, not typed in a form the box cannot take", async () => {
    await mount();
    const from = host.querySelector<HTMLInputElement>('input[name="startsOn"]') as HTMLInputElement;
    Object.defineProperty(from, "validity", { value: { badInput: true }, configurable: true });
    await press("Save promotion");
    expect(alerts()).toContain("From: Finish the date, or clear it.");
    expect(server.addPromoAction).not.toHaveBeenCalled();
  });

  const notTaken = "That press was not taken";
  const send = (field: string) => act(async () => host.querySelector(`input[name="${field}"]`)!.closest("form")!.requestSubmit());

  it("answers a second promotion entered while the first saves, and keeps it in its boxes", async () => {
    let answer: (v: unknown) => void = () => undefined;
    server.addPromoAction.mockImplementation(() => new Promise((resolve) => (answer = resolve)));
    await mount();
    await fill('input[name="startsOn"]', "2026-12-10");
    await fill('input[name="endsOn"]', "2026-12-12");
    await fill('input[name="sku"]', "CAP");
    await send("sku");
    await send("sku");
    expect(host.textContent).not.toContain(notTaken);
    await fill('input[name="sku"]', "SOCK");
    await send("sku");
    expect(host.textContent).toContain(notTaken);
    await act(async () => answer({ ok: true, promoId: "p2" }));
    await act(async () => undefined);
    expect(server.addPromoAction).toHaveBeenCalledTimes(1);
    expect(host.querySelector<HTMLInputElement>('input[name="sku"]')?.value).toBe("SOCK");
  });

  it("answers a second workbook with another factor while the first is prepared", async () => {
    server.downloadWorkbookAction.mockImplementation(() => new Promise(() => undefined));
    await mount();
    await fill('input[name="promoFactor"]', "1.5");
    await fill('input[name="promoFrom"]', "2026-12-01");
    await fill('input[name="promoTo"]', "2026-12-05");
    await send("promoFactor");
    await send("promoFactor");
    expect(host.textContent).not.toContain(notTaken);
    await fill('input[name="promoFactor"]', "3");
    await send("promoFactor");
    expect(host.textContent).toContain(notTaken);
    expect(server.downloadWorkbookAction).toHaveBeenCalledTimes(1);
  });

  it("answers another press on a purchase order while its receipt is recorded", async () => {
    server.receiveOrderAction.mockImplementation(() => new Promise(() => undefined));
    await mount();
    await fill(qty, "40");
    await press("Record receipt");
    await press("Yes, record receipt");
    await press("Recording receipt");
    expect(host.textContent).not.toContain(notTaken);
    await press("Save date");
    expect(host.textContent).toContain(notTaken);
    expect(host.querySelector<HTMLInputElement>(qty)?.value).toBe("40");
  });

  it("asks the workbook for all three promotion fields or none", async () => {
    await mount();
    await fill('input[name="promoFrom"]', "2026-12-01");
    await press("Download workbook");
    expect(alerts()).toContain("Add a factor and an end date for the promotion, or leave all three empty.");
    expect(host.querySelector('input[name="promoFactor"]')?.getAttribute("aria-invalid")).toBe("true");
    expect(server.downloadWorkbookAction).not.toHaveBeenCalled();
  });

  it("does not make the workbook without a promotion date that was only half typed", async () => {
    await mount();
    for (const name of ["promoFrom", "promoTo"]) Object.defineProperty(host.querySelector(`input[name="${name}"]`), "validity", { configurable: true, get: () => ({ badInput: name === "promoTo" }) });
    await press("Download workbook");
    expect(server.downloadWorkbookAction).not.toHaveBeenCalled();
    expect(alerts()).toContain("Finish the date, or clear it.");
    expect(document.activeElement).toBe(host.querySelector('input[name="promoTo"]'));
  });

  it("keeps the notice region on the page before anything is said", async () => {
    await mount();
    const region = host.querySelector(".answers [role=status]");
    expect(region?.textContent).toBe("");
    server.removePromoAction.mockResolvedValue({ ok: true });
    await press("Remove promotion: Studio Tee (TEE-1), factor 1.5, 2026-12-01 to 2026-12-07");
    expect(host.querySelector(".answers [role=status]")).toBe(region);
    expect(region?.textContent).toBe("Promotion removed.");
  });
});

describe("what was ordered since the plan", () => {
  it("is named in place of a quantity, and the gap until it lands is warned about", async () => {
    server.loadPlanAction.mockResolvedValue({
      ok: true,
      plan: { ...PLAN, lines: [line({ available: 0, suggestedQty: 0, orderedSince: 60, openSince: 60, shortage: "out_of_stock" })], orders: [] },
    });
    await mount();
    const cells = [...host.querySelectorAll("section[aria-labelledby=exceptions] tbody :is(th, td)")].map((td) => td.textContent);
    expect(cells[2]).toBe("+60 ordered since the planOut of stock until it arrives");
    expect(cells[6]).toBe("none, 60 ordered since the plan");
  });

  it("is read again after an order changes, so what was just placed is not offered", async () => {
    server.moveOrderAction.mockResolvedValue({ ok: true, orders: [order({})] });
    await mount();
    expect(server.loadPlanAction).toHaveBeenCalledTimes(1);
    await press("Mark shipped");
    await press("Yes, mark shipped");
    expect(server.loadPlanAction).toHaveBeenCalledTimes(2);
  });

  it("is read again after a refused change, with the orders, so no button that is no longer valid stays", async () => {
    server.moveOrderAction.mockResolvedValue({ ok: false, code: "conflict", message: "an order that is cancelled cannot become shipped" });
    await mount();
    server.loadOrdersAction.mockResolvedValue({ ok: true, orders: [order({ status: "cancelled", nextStatuses: [], canReceive: false })] });
    await press("Mark shipped");
    await press("Yes, mark shipped");
    expect(button("Mark shipped")).toBeUndefined();
    expect(button("Cancel order for Borealis")).toBeUndefined();
    expect(server.loadPlanAction).toHaveBeenCalledTimes(2);
    expect(alerts()).toContain("an order that is cancelled cannot become shipped");
  });

  it("sends the count the screen showed with a receipt, and empties the boxes when that count is out of date", async () => {
    server.receiveOrderAction.mockResolvedValue({ ok: false, code: "stale", message: "a receipt for SOCK was recorded while this page was open" });
    await mount();
    await fill(qty, "40");
    await press("Record receipt");
    await press("Yes, record receipt");
    expect(server.receiveOrderAction).toHaveBeenCalledWith(expect.objectContaining({ lines: [{ lineId: 1, quantity: 40, received: 0 }] }));
    expect(host.querySelector<HTMLInputElement>(qty)?.value).toBe("");
  });
});

describe("a number typed before someone else changed the record", () => {
  const again = async () => {
    await act(async () => root.unmount());
    root = createRoot(host);
    await mount();
  };
  const stock = (over: Record<string, number>) => order({ lines: [{ id: 1, sku: "SOCK", description: "Wool Sock", ordered: 100, received: 0, open: 100, overReceived: false, ...over } as OrderView["lines"][number]] });

  it("sends the count a receipt was typed against, and says that it has moved", async () => {
    server.receiveOrderAction.mockResolvedValue({ ok: false, code: "stale", message: "a receipt for SOCK was recorded while this page was open" });
    await mount();
    await fill(qty, "50");
    server.loadOrdersAction.mockResolvedValue({ ok: true, orders: [stock({ received: 50, open: 50 })] });
    await again();
    expect(host.textContent).toContain("Received for SOCK has changed since you typed here. It is now 50.");
    await press("Record receipt");
    await press("Yes, record receipt");
    expect(server.receiveOrderAction).toHaveBeenCalledWith(expect.objectContaining({ lines: [{ lineId: 1, quantity: 50, received: 0 }] }));
  });

  it("sends the quantity a draft was typed against, and says that it has moved", async () => {
    const draft = (ordered: number) => order({ status: "draft", orderedOn: null, expectedOn: null, canReceive: false, nextStatuses: ["ordered", "cancelled"], lines: [{ id: 1, sku: "SOCK", description: "Wool Sock", ordered, received: 0, open: ordered, overReceived: false } as OrderView["lines"][number]] });
    server.loadOrdersAction.mockResolvedValue({ ok: true, orders: [draft(156)] });
    server.editOrderAction.mockResolvedValue({ ok: false, code: "stale", message: "SOCK was changed while this page was open" });
    await mount();
    await fill('input[aria-label="Quantity of SOCK to order"]', "200");
    expect(host.textContent).toContain("Not saved yet.");
    server.loadOrdersAction.mockResolvedValue({ ok: true, orders: [draft(90)] });
    await again();
    expect(host.textContent).toContain("SOCK was changed by someone else since you typed here. It is now 90.");
    await press("Save quantities");
    expect(server.editOrderAction).toHaveBeenCalledWith(expect.objectContaining({ lines: [{ lineId: 1, quantity: 200, seen: 156 }] }));
  });

  it("takes the new count once the person's own correction is what moved it", async () => {
    server.loadOrdersAction.mockResolvedValue({ ok: true, orders: [stock({ received: 50, open: 50 })] });
    server.correctReceiptAction.mockResolvedValue({ ok: true, orders: [stock({ received: 45, open: 55 })] });
    server.receiveOrderAction.mockResolvedValue({ ok: true, orders: [stock({ received: 55, open: 45 })] });
    await mount();
    await fill(qty, "10");
    await fill('input[name="back"]', "5");
    await act(async () => host.querySelector('input[name="back"]')!.closest("form")!.requestSubmit());
    await press("Record receipt");
    await press("Yes, record receipt");
    expect(server.receiveOrderAction).toHaveBeenCalledWith(expect.objectContaining({ lines: [{ lineId: 1, quantity: 10, received: 45 }] }));
  });
});

describe("another tab", () => {
  const signedOutElsewhere = async () =>
    act(async () => {
      window.localStorage.removeItem("apiKey");
      window.dispatchEvent(new StorageEvent("storage", { key: "apiKey" }));
    });

  it("signing out there takes this page's figures and buttons away", async () => {
    await mount();
    expect(button("Create order for Acme Goods")).toBeDefined();
    await signedOutElsewhere();
    expect(button("Create order for Acme Goods")).toBeUndefined();
    expect(button("Mark shipped")).toBeUndefined();
    expect(host.querySelector('input[aria-label="API key"]')).not.toBeNull();
  });

  it("an answer that was still on its way for the old key is dropped", async () => {
    let answer: (v: unknown) => void = () => undefined;
    server.loadPlanAction.mockImplementation(() => new Promise((resolve) => (answer = resolve)));
    await mount();
    await signedOutElsewhere();
    await act(async () => answer({ ok: true, plan: PLAN }));
    expect(host.querySelector("[data-testid=plan-date]")).toBeNull();
  });
});

describe("the alerts, the Sheets paste and a removed promotion", () => {
  it("opens the alerts it counts", async () => {
    server.loadPlanAction.mockResolvedValue({
      ok: true,
      plan: { ...PLAN, alerts: [{ kind: "out_of_stock", eventRef: "start", asOf: "2026-11-24", sku: "SOCK", product: "Wool Sock", raisedAt: "2026-11-24T06:00:00Z" }] },
    });
    await mount();
    const details = host.querySelector("details.inv-alerts");
    expect(details?.querySelector("summary")?.textContent).toBe("1 alert raised so far");
    expect(details?.querySelector("li")?.textContent).toBe("2026-11-24: Wool Sock (SOCK), out of stock");
  });

  it("puts the Sheets paste on the clipboard, and saves no file", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    const clicked = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    server.exportPurchaseOrdersAction.mockResolvedValue({ ok: true, filename: "po.tsv", mimeType: "text/tab-separated-values", base64: Buffer.from("sku\tqty\r\nTEE-1\t60\r\n").toString("base64") });
    await mount();
    await press("Sheets paste for Acme Goods");
    expect(writeText).toHaveBeenCalledWith("sku\tqty\r\nTEE-1\t60\r\n");
    expect(clicked).not.toHaveBeenCalled();
    expect(host.querySelector(".answers [role=status]")?.textContent).toContain("Copied.");
    clicked.mockRestore();
  });

  it("offers Undo after a promotion is removed, which enters it again", async () => {
    server.removePromoAction.mockResolvedValue({ ok: true, promoId: "p1" });
    server.addPromoAction.mockResolvedValue({ ok: true, promoId: "p2" });
    await mount();
    await press("Remove promotion: Studio Tee (TEE-1), factor 1.5, 2026-12-01 to 2026-12-07");
    await press("Undo");
    expect(server.addPromoAction).toHaveBeenCalledWith({ apiKey: "aah_stored_key_1", sku: "TEE-1", startsOn: "2026-12-01", endsOn: "2026-12-07", factor: 1.5, note: "fixture" });
    expect(host.querySelector(".answers [role=status]")?.textContent).toBe("Promotion put back.");
    expect(document.activeElement?.id).toBe("promo");
  });
});

describe("what was added after a week of real use", () => {
  const heads = (region: string) => [...host.querySelectorAll(`[aria-label="${region}"] th`)].map((th) => th.textContent?.replace(/ [▲▼]$/, ""));
  const names = () => [...host.querySelectorAll('[aria-label="All variants, scrollable"] tbody tr th:first-child')].map((td) => td.textContent);

  it("has the quantity to order beside the name, says the period of the revenue, and sorts by a column", async () => {
    await mount();
    expect(heads("All variants, scrollable").slice(0, 2)).toEqual(["Variant", "Order"]);
    expect(heads("All variants, scrollable")).toContain("Revenue, all time");
    await press("Variant");
    expect(names()).toEqual(["Studio Tee TEE-1", "Wool Sock SOCK"]);
    await press("Variant ▲");
    expect(names()).toEqual(["Wool Sock SOCK", "Studio Tee TEE-1"]);
  });

  it("works the plan out again on a press, and says a saved promotion needs that", async () => {
    server.recalculatePlanAction.mockResolvedValue({ ok: true, asOf: "2026-11-25" });
    await mount();
    await press("Recalculate plan");
    expect(server.recalculatePlanAction).toHaveBeenCalledWith({ apiKey: "aah_stored_key_1" });
    expect(server.loadPlanAction).toHaveBeenCalledTimes(2);
    expect(host.textContent).toContain("Plan recalculated for 2026-11-25.");
  });

  it.each([
    ["answered", () => server.recalculatePlanAction.mockResolvedValue({ ok: true, asOf: "2026-11-25" })],
    ["not answered", () => server.recalculatePlanAction.mockRejectedValue(new Error("offline"))],
  ])("does not say it is still recalculating after a quick press was %s", async (_, answer) => {
    answer();
    await mount();
    await press("Recalculate plan");
    await act(async () => new Promise((done) => setTimeout(done, 80)));
    expect(document.getElementById("announcer")?.textContent ?? "").not.toContain("Recalculating");
  });

  it("receives everything open with one press and the usual question, and labels each figure for a narrow screen", async () => {
    server.receiveOrderAction.mockResolvedValue({ ok: true, orders: [order({})] });
    await mount();
    await press("Receive all open");
    expect(dialog()?.textContent).toContain("Record 100 units as received?");
    expect(server.receiveOrderAction).not.toHaveBeenCalled();
    await press("Yes, record receipt");
    expect(server.receiveOrderAction.mock.calls[0]?.[0]).toMatchObject({ lines: [{ lineId: 1, quantity: 100, received: 0 }] });
    expect([...host.querySelectorAll('[data-testid="order-o1"] tbody :is(th, td)')].map((td) => td.getAttribute("data-label"))).toEqual([null, "Ordered", "Received", "Open", "Receive"]);
  });

  it("gives every order its file, in any state", async () => {
    server.loadOrdersAction.mockResolvedValue({ ok: true, orders: [order({}), order({ id: "o2", supplier: "Cedar", status: "received", openUnits: 0, canReceive: false, nextStatuses: [] })] });
    server.exportOrderAction.mockResolvedValue({ ok: false, code: "failed", message: "The export failed. Try again." });
    await mount();
    await press("Order from Cedar: CSV");
    expect(server.exportOrderAction).toHaveBeenCalledWith({ apiKey: "aah_stored_key_1", orderId: "o2", format: "csv" }, expect.any(AbortSignal));
    expect(button("Order from Borealis: Excel")).toBeDefined();
    expect(button("Order from Borealis: Copy for Sheets")).toBeDefined();
  });

  it("tells apart the download buttons of two orders from one supplier", async () => {
    server.loadOrdersAction.mockResolvedValue({ ok: true, orders: [order({ supplier: "Cedar", status: "cancelled", nextStatuses: [], canReceive: false }), order({ id: "o2", supplier: "Cedar", status: "received", openUnits: 0, canReceive: false, nextStatuses: [] })] });
    await mount();
    const names = [...host.querySelectorAll("button")].map((b) => b.getAttribute("aria-label") ?? "").filter((n) => n.startsWith("Order from Cedar") && n.endsWith(": CSV"));
    expect(names).toEqual(["Order from Cedar, order 1 of 2, cancelled: CSV", "Order from Cedar, order 2 of 2, received: CSV"]);
  });

  it("says received goods are received, not still on order", async () => {
    server.loadPlanAction.mockResolvedValue({ ok: true, plan: { ...PLAN, lines: [line({ suggestedQty: 0, orderedSince: 204, openSince: 0, receivedSince: 204 })], orders: [] } });
    await mount();
    expect(host.textContent).toContain("204 received since the plan");
    expect(host.textContent).toContain("none, 204 received since the plan");
    expect(host.textContent).not.toContain("+204 ordered since the plan");
  });
});

describe("a saved draft, typed quantities and what backing out leaves", () => {
  const draft = () =>
    order({
      id: "3f9a2c1b-0000-4000-8000-000000000001", supplier: "Acme Goods", status: "draft", nextStatuses: ["ordered", "cancelled"], canReceive: false, expectedOn: null,
      lines: [{ id: 5, sku: "TEE-1", description: "Studio Tee", ordered: 250, received: 0, open: 250, overReceived: false, unitCost: null }],
    });
  const box = 'input[aria-label="Quantity of TEE-1 to order"]';

  it("shows the saved quantities on the supplier's card, not the plan's suggestion", async () => {
    server.loadOrdersAction.mockResolvedValue({ ok: true, orders: [draft()] });
    await mount();
    const card = host.querySelector('[data-testid="po-Acme Goods"]')?.textContent ?? "";
    expect(card).toContain("250 x Studio Tee (TEE-1)");
    expect(card).toContain("Saved as order PO-3F9A2C1B.");
    expect(card).not.toContain("60 x");
  });

  it("makes no file from the plan's side while a quantity is typed and not saved", async () => {
    server.loadOrdersAction.mockResolvedValue({ ok: true, orders: [draft()] });
    server.exportPurchaseOrdersAction.mockResolvedValue({ ok: false, code: "failed", message: "The export failed. Try again." });
    await mount();
    await fill(box, "300");
    for (const name of ["CSV for Acme Goods", "All suppliers, CSV"]) {
      await press(name);
      expect(alerts().join(" "), name).toContain("Save the new quantities under Purchase orders first");
    }
    expect(server.exportPurchaseOrdersAction).not.toHaveBeenCalled();
    await fill(box, "250");
    await press("CSV for Acme Goods");
    expect(server.exportPurchaseOrdersAction).toHaveBeenCalledTimes(1);
  });

  it("puts the Receive boxes back, and the focus on the button, when Receive all open is put off", async () => {
    await mount();
    await press("Receive all open");
    expect(host.querySelector<HTMLInputElement>(qty)?.value).toBe("100");
    await press("Not yet");
    expect(host.querySelector<HTMLInputElement>(qty)?.value).toBe("");
    expect(document.activeElement?.textContent).toBe("Receive all open");
  });

  it("says which factor is used when a larger one already covers some of the days", async () => {
    server.addPromoAction.mockResolvedValue({ ok: true, promoId: "p2" });
    await mount();
    await fill('input[name="startsOn"]', "2026-12-05");
    await fill('input[name="endsOn"]', "2026-12-09");
    await fill('input[name="factor"]', "1.2");
    await press("Save promotion");
    expect(host.textContent).toContain("A factor of 1.5 already covers some of these days, and the larger one is used there");
  });

  it("puts the focus on the notice after a promotion is saved, so that a second press removes nothing, and its removal can be undone", async () => {
    server.addPromoAction.mockResolvedValue({ ok: true, promoId: "p2" });
    await mount();
    await fill('input[name="startsOn"]', "2026-12-10");
    await fill('input[name="endsOn"]', "2026-12-12");
    await fill('input[name="factor"]', "2");
    await press("Save promotion");
    expect([document.activeElement?.tagName, document.activeElement?.textContent]).toEqual(["DIV", "Promotion saved. Press Recalculate plan to use it.UndoDismiss"]);
    // the plan on screen never listed it, and it can still be put back after Undo
    server.removePromoAction.mockResolvedValue({ ok: true });
    await press("Undo");
    await press("Undo");
    expect(server.addPromoAction).toHaveBeenLastCalledWith({ apiKey: "aah_stored_key_1", sku: undefined, startsOn: "2026-12-10", endsOn: "2026-12-12", factor: 2, note: undefined });
    expect(server.addPromoAction).toHaveBeenCalledTimes(2);
  });

  it("says when an inbound date has moved since the plan, and that a saved date needs a recalculation", async () => {
    server.loadPlanAction.mockResolvedValue({ ok: true, plan: { ...PLAN, lines: [line({ incoming: 408, inboundSource: "orders", inboundExpectedOn: "2027-01-11", inboundWas: "2026-12-05" })] } });
    server.setExpectedDateAction.mockResolvedValue({ ok: true, orders: [order({ expectedOn: "2027-01-11" })] });
    await mount();
    expect(host.textContent).toContain("+408 inbound, due 2027-01-11The plan had 2026-12-05. Recalculate it for new run-out dates.");
    await fill('input[type="date"][aria-label^="Expected date for"]', "2027-01-11");
    await press("Save date");
    expect(host.querySelector(".answers [role=status]")?.textContent).toContain("Press Recalculate plan to update the run-out dates and suggested quantities.");
  });
});

describe("goods that have arrived", () => {
  it("are not said to be on the way, or waited for", async () => {
    server.loadPlanAction.mockResolvedValue({
      ok: true,
      plan: { ...PLAN, lines: [line({ available: 0, incoming: 0, suggestedQty: 0, receivedSince: 408, inboundSource: "orders", inboundExpectedOn: null, shortage: "out_of_stock" })], orders: [] },
    });
    await mount();
    const cells = [...host.querySelectorAll("section[aria-labelledby=exceptions] tbody :is(th, td)")].map((td) => td.textContent);
    expect(cells[2]).toBe("408 received since the plan");
    expect(cells[6]).toBe("none, 408 received since the plan");
    expect(host.textContent).not.toContain("until it arrives");
    expect(host.textContent).not.toContain("on the way");
  });
});

describe("more than was ordered", () => {
  it("is refused on its own box, naming the tick that lets it through, before anything is asked or sent", async () => {
    await mount();
    await fill(qty, "400");
    await press("Record receipt");
    const box = host.querySelector<HTMLInputElement>(qty) as HTMLInputElement;
    expect(dialog()).toBeNull();
    expect(box.getAttribute("aria-invalid")).toBe("true");
    expect(document.activeElement).toBe(box);
    expect(host.querySelector(`#${box.getAttribute("aria-describedby")}`)?.textContent).toBe(
      'SOCK has 100 still to come, so 400 is too many. To record it anyway, tick "Accept more than ordered" and press Record receipt again.',
    );
    expect(server.receiveOrderAction).not.toHaveBeenCalled();
    // ticking it takes the sentence away, and the press then asks
    await act(async () => host.querySelector<HTMLInputElement>('input[type="checkbox"]')?.click());
    expect(box.getAttribute("aria-invalid")).toBeNull();
    await press("Record receipt");
    expect(dialog()?.textContent).toContain("Record 400 units as received?");
  });
});

describe("goods on an order cancelled since the plan", () => {
  const gone = line({ name: "Black Tee", incoming: 0, inboundSource: "orders", inboundCancelled: 408, suggestedQty: 0, needsReorder: false, available: 0, shortage: "out_of_stock" });

  it("asks for the plan to be recalculated where the suggestion would have read as nothing to do", async () => {
    server.loadPlanAction.mockResolvedValue({ ok: true, plan: { ...PLAN, lines: [gone] } });
    await mount();
    const [short, all] = [...host.querySelectorAll("table")].filter((t) => t.textContent?.includes("Black Tee"));
    expect(short.querySelector("tbody tr")?.textContent).toContain("408 cancelled since the plan");
    expect(short.querySelector("tbody tr td:nth-child(7)")?.textContent).toBe("Recalculate the plan");
    expect(all.querySelector("tbody tr td:nth-child(2)")?.textContent).toBe("Recalculate the plan");
    expect(host.textContent).toContain("An order this plan counted on was cancelled, so some suggested quantities are too low or missing. Press Recalculate plan to get them.");
  });

  it("says nothing once as much has been ordered again", async () => {
    server.loadPlanAction.mockResolvedValue({ ok: true, plan: { ...PLAN, lines: [{ ...gone, orderedSince: 408, openSince: 408 }] } });
    await mount();
    expect(host.textContent).not.toContain("Recalculate the plan");
    expect(host.textContent).not.toContain("An order this plan counted on was cancelled");
  });

  it("says in the answer to a cancel of a placed order that the plan needs recalculating", async () => {
    server.moveOrderAction.mockResolvedValue({ ok: true, orders: [order({ status: "cancelled", nextStatuses: [], canReceive: false })] });
    await mount();
    await press("Cancel order for Borealis");
    await press("Yes, cancel order");
    expect(host.querySelector('[role="status"]')?.textContent).toBe("Borealis: cancelled. Press Recalculate plan to update the suggested quantities.");
  });
});

describe("the answer pinned over the page", () => {
  const paste = async () => {
    server.exportPurchaseOrdersAction.mockResolvedValue({ ok: false, code: "failed", message: "The export failed. Try again." });
    await mount();
    await press("Sheets paste for Acme Goods");
    expect(host.querySelector(".answers")?.textContent).toContain("The export failed.");
  };
  const escape = async (from: Element) => act(async () => void from.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })));

  it("is closed by Escape", async () => {
    await paste();
    await escape(document.activeElement ?? document.body);
    expect(host.querySelector(".answers")?.textContent).toBe("");
  });

  it("is closed by its Dismiss button, which puts the person back where they were", async () => {
    await paste();
    const came = host.querySelector<HTMLInputElement>('input[type="search"]') as HTMLInputElement;
    await act(async () => came.focus());
    await press("Dismiss");
    expect(host.querySelector(".answers")?.textContent).toBe("");
    expect(document.activeElement).toBe(came);
  });

  const tab = (from: Element, shiftKey = false) => act(async () => void from.dispatchEvent(new KeyboardEvent("keydown", { key: "Tab", shiftKey, bubbles: true })));
  const saved = async () => {
    server.addPromoAction.mockResolvedValue({ ok: true, promoId: "p2" });
    await mount();
    await fill('input[name="startsOn"]', "2026-12-10");
    await fill('input[name="endsOn"]', "2026-12-12");
    await fill('input[name="factor"]', "2");
    await press("Save promotion");
    expect(document.activeElement?.textContent).toContain("Promotion saved.");
  };

  it("hands Tab back to where the person was once it leaves a notice the keyboard was moved to", async () => {
    await saved();
    const from = button("Save promotion") as HTMLButtonElement;
    const box = document.activeElement as HTMLElement;
    // still inside the notice: the browser goes on to its buttons
    await tab(box);
    expect(document.activeElement).toBe(box);
    const undo = button("Undo") as HTMLButtonElement;
    await act(async () => undo.focus());
    await tab(undo);
    expect(document.activeElement).toBe(undo);
    // past the last one: the browser moves on from the button the person pressed, not from the top of the page
    const dismiss = button("Dismiss") as HTMLButtonElement;
    await act(async () => dismiss.focus());
    await tab(dismiss);
    expect(document.activeElement).toBe(from);
  });

  it("does the same for Shift and Tab out of the top of it", async () => {
    await saved();
    await tab(document.activeElement as HTMLElement, true);
    expect(document.activeElement).toBe(button("Save promotion"));
  });

  it("leaves Tab alone for someone who walked into the answers themselves", async () => {
    await paste();
    const came = host.querySelector<HTMLInputElement>('input[type="search"]') as HTMLInputElement;
    await act(async () => came.focus());
    const dismiss = button("Dismiss") as HTMLButtonElement;
    await act(async () => dismiss.focus());
    await tab(dismiss);
    expect(document.activeElement).toBe(dismiss);
  });
  it("leaves Escape to a question or a box that has it", async () => {
    await paste();
    await escape(host.querySelector('input[type="search"]') as Element);
    expect(host.querySelector(".answers")?.textContent).toContain("The export failed.");
  });
});

describe("what was taken back since the plan (round 34)", () => {
  const counted = line({ name: "Black Tee", available: 408, suggestedQty: 0, needsReorder: false, shortage: null, takenBackSince: 408 });

  it("says which figures still count goods that were taken back, and asks for the plan to be recalculated", async () => {
    server.loadPlanAction.mockResolvedValue({ ok: true, plan: { ...PLAN, lines: [counted] } });
    await mount();
    const all = [...host.querySelectorAll("table")].find((t) => t.textContent?.includes("Black Tee"));
    expect(all?.textContent).toContain("408 taken back since the plan, still counted as on hand");
    expect(all?.querySelector("tbody tr td:nth-child(2)")?.textContent).toBe("Recalculate the plan");
    expect(host.textContent).toContain("A receipt this plan counted was taken back, so its stock, shortages and suggested quantities count goods that did not arrive. Press Recalculate plan to put them right.");
  });

  it("says in the answer to a cancel that the plan was recalculated when it was", async () => {
    server.moveOrderAction.mockResolvedValue({ ok: true, replanned: true, orders: [order({ status: "cancelled", nextStatuses: [], canReceive: false })] });
    await mount();
    await press("Cancel order for Borealis");
    await press("Yes, cancel order");
    expect(host.querySelector('[role="status"]')?.textContent).toBe("Borealis: cancelled. The plan is recalculated without it.");
  });

  it("says so for a removed promotion too, and to press Recalculate plan when it could not be", async () => {
    server.removePromoAction.mockResolvedValue({ ok: true, promoId: "p1", replanned: true });
    await mount();
    await press("Remove promotion: Studio Tee (TEE-1), factor 1.5, 2026-12-01 to 2026-12-07");
    expect(host.querySelector('[role="status"]')?.textContent).toBe("Promotion removed and the plan recalculated without it.");
    server.removePromoAction.mockResolvedValue({ ok: true, promoId: "p1", replanned: false });
    await press("Remove promotion: Studio Tee (TEE-1), factor 1.5, 2026-12-01 to 2026-12-07");
    expect(host.querySelector('[role="status"]')?.textContent).toBe("Promotion removed. Press Recalculate plan to leave it out of the figures.");
  });

  it("works the plan out again when the Undo puts back a promotion the plan had been recalculated without", async () => {
    server.removePromoAction.mockResolvedValue({ ok: true, promoId: "p1", replanned: true });
    server.addPromoAction.mockResolvedValue({ ok: true, promoId: "p2" });
    server.recalculatePlanAction.mockResolvedValue({ ok: true, asOf: "2026-11-24" });
    await mount();
    await press("Remove promotion: Studio Tee (TEE-1), factor 1.5, 2026-12-01 to 2026-12-07");
    await press("Undo");
    expect(server.recalculatePlanAction).toHaveBeenCalledTimes(1);
    expect(host.querySelector('[role="status"]')?.textContent).toBe("Promotion put back.");
  });
});
