// @vitest-environment jsdom
/** Reading the store's stock and naming who products are ordered from, on the Inventory page. The calls are stand-ins. */
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const calls = vi.hoisted(() => ({ stockSetup: vi.fn(), readStock: vi.fn(), saveSupplier: vi.fn() }));
vi.mock("@/lib/api", async (original) => ({ ...(await original<typeof import("@/lib/api")>()), api: calls }));

import { StockSetup } from "@/components/StockSetup";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const VIEW = {
  suppliers: [{ name: "Acme Goods", lead_time_days: 9 }],
  products: [{ id: "v1", product_title: "Studio Tee", variant_title: "Default Title", sku: "TEE-1", supplier: "Acme Goods" }],
};

let root: Root;
let box: HTMLDivElement;
const changed = vi.fn();

const press = async (label: string) => {
  const button = [...box.querySelectorAll("button")].find((b) => b.textContent === label);
  expect(button, label).toBeTruthy();
  await act(async () => button!.click());
  await act(async () => new Promise((done) => setTimeout(done, 0)));
};
const type = (name: string, value: string) => {
  box.querySelector<HTMLInputElement>(`input[name="${name}"]`)!.value = value;
};

beforeEach(async () => {
  window.localStorage.setItem("apiKey", "test-key-0000000");
  calls.stockSetup.mockResolvedValue(VIEW);
  box = document.body.appendChild(document.createElement("div"));
  root = createRoot(box);
  await act(async () => root.render(createElement(StockSetup, { changed })));
  await act(async () => new Promise((done) => setTimeout(done, 0)));
});

afterEach(async () => {
  await act(async () => root.unmount());
  box.remove();
  vi.clearAllMocks();
});

describe("setting up stock planning from the page", () => {
  it("reads the store's stock and then reads the plan again", async () => {
    calls.readStock.mockResolvedValue({ variants: 1, store: "Bakery" });
    await press("Read stock from the store");
    expect(calls.readStock).toHaveBeenCalledTimes(1);
    expect(changed).toHaveBeenCalledTimes(1);
    expect(box.textContent).toContain("Read 1 product from Bakery. The plan is made.");
  });

  it("saves a supplier for the ticked products, with the cost in cents", async () => {
    calls.saveSupplier.mockResolvedValue({ name: "Acme Goods", lead_time_days: 12, products: 1 });
    type("name", "Acme Goods");
    type("lead_time_days", "12");
    box.querySelector<HTMLInputElement>('input[name="product"]')!.checked = true;
    type("unit_cost", "12.50");
    type("currency", "usd");
    await press("Save supplier");
    expect(calls.saveSupplier).toHaveBeenCalledWith({ name: "Acme Goods", lead_time_days: 12, products: ["v1"], moq: undefined, pack_size: undefined, unit_cost_minor: 1250, currency: "USD" });
    expect(box.textContent).toContain("Acme Goods is saved, with a lead time of 12 days, for 1 product.");
  });

  it("keeps a yen cost as typed, since yen has no cents, and refuses cents for it", async () => {
    calls.saveSupplier.mockResolvedValue({ name: "Osaka", lead_time_days: 5, products: 0 });
    type("name", "Osaka");
    type("lead_time_days", "5");
    type("currency", "jpy");
    type("unit_cost", "500.50");
    await press("Save supplier");
    expect(calls.saveSupplier).not.toHaveBeenCalled();
    expect(box.textContent).toContain("Unit cost: JPY has no cents, so write a whole amount.");
    type("unit_cost", "500");
    await press("Save supplier");
    expect(calls.saveSupplier).toHaveBeenCalledWith(expect.objectContaining({ unit_cost_minor: 500, currency: "JPY" }));
  });

  it("says the longest lead time there is before the server has to", async () => {
    type("name", "Acme Goods");
    type("lead_time_days", "400");
    await press("Save supplier");
    expect(calls.saveSupplier).not.toHaveBeenCalled();
    expect(box.textContent).toContain("Lead time in days: 365 is the most.");
  });

  it("names a store that could not be read", async () => {
    calls.readStock.mockResolvedValue({ variants: 1, store: "one.myshopify.com", not_read: ["two.myshopify.com was not read: it sells in EUR and the plan is in USD."] });
    await press("Read stock from the store");
    expect(box.textContent).toContain("Read 1 product from one.myshopify.com. The plan is made. two.myshopify.com was not read");
  });

  it("says which box is wrong and sends nothing", async () => {
    type("name", "Acme Goods");
    type("lead_time_days", "soon");
    await press("Save supplier");
    expect(calls.saveSupplier).not.toHaveBeenCalled();
    expect(box.textContent).toContain("Lead time in days: write a whole number of 0 or more.");
  });
});
