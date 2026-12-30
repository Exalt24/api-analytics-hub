// @vitest-environment jsdom
/**
 * The Inventory page as a person meets it: what a viewer is offered, a press that cannot be taken back asking first, one change at a time, a lost answer,
 * a slow server, the promotions that were entered, what is on the way to a short variant, and a refused field named beside itself. The server actions are stand-ins.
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
  moveOrderAction: vi.fn(),
  receiveOrderAction: vi.fn(),
  setExpectedDateAction: vi.fn(),
  addPromoAction: vi.fn(),
  removePromoAction: vi.fn(),
  exportPurchaseOrdersAction: vi.fn(),
  downloadWorkbookAction: vi.fn(),
}));
vi.mock("@/app/inventory/actions", () => server);
vi.mock("@/app/account-actions", () => ({ accountAction: server.accountAction }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const line = (over: Partial<LineView>): LineView => ({
  variantId: "v1", name: "Studio Tee", sku: "TEE-1", supplier: "Acme Goods", status: "ok", stockReadOn: "2026-11-24", available: 10, incoming: 0, velocity: 2, velocitySd: 0,
  countedDays: 20, outDays: 8, unknownDays: 0, windowDays: 28, trendRatio: null, revenue: "USD 1,000.00", coverDays: 5, forecastCoverDays: 5, stockoutDate: "2026-11-29", leadTimeDays: 9,
  safetyStock: 0, reorderPoint: 18, needsReorder: true, suggestedQty: 60, abcClass: "A", label: "best_seller", shortage: "cover_below_lead_time", inboundSource: "none",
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

describe("what the planner reads", () => {
  it("shows what is on the way to a short variant and warns when the stock is gone first", async () => {
    await mount();
    const rows = [...host.querySelectorAll("section[aria-labelledby=exceptions] tbody tr")].map((r) => [...r.querySelectorAll("td")].map((td) => td.textContent));
    expect(rows[0]?.[2]).toBe("+408 inbound, due 2026-12-05Runs out before it arrives");
    expect(rows[1]?.[2]).toBe("+408 inbound");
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
    expect(document.activeElement?.id).toBe("promo");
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
    await fill(qty, "400");
    await press("Record receipt");
    await press("Yes, record receipt");
    expect(host.querySelector<HTMLInputElement>(qty)?.value).toBe("400");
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
    expect(alerts()).toContain("From: Use a date like 2026-12-01");
    expect(from?.getAttribute("aria-invalid")).toBe("true");
    expect(host.querySelector(`#${from?.getAttribute("aria-describedby")}`)?.textContent).toContain("From:");
    expect(document.activeElement).toBe(from);
    expect(button("Try again")).toBeUndefined();
    expect(server.addPromoAction).not.toHaveBeenCalled();
  });

  it("asks the workbook for all three promotion fields or none", async () => {
    await mount();
    await fill('input[name="promoFrom"]', "2026-12-01");
    await press("Download workbook");
    expect(alerts()).toContain("Add a factor and an end date for the promotion, or leave all three empty.");
    expect(host.querySelector('input[name="promoFactor"]')?.getAttribute("aria-invalid")).toBe("true");
    expect(server.downloadWorkbookAction).not.toHaveBeenCalled();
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
