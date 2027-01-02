// @vitest-environment jsdom
/** Reading the store's stock and naming who products are ordered from, on the Inventory page. The calls are stand-ins. */
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const calls = vi.hoisted(() => ({ stockSetup: vi.fn(), readStock: vi.fn(), saveSupplier: vi.fn(), clearSupplier: vi.fn(), removeSupplier: vi.fn() }));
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
  window.sessionStorage.clear();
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

  it("refuses figures with no product to hold them, rather than dropping them", async () => {
    type("name", "Osaka");
    type("lead_time_days", "5");
    type("moq", "24");
    await press("Save supplier");
    expect(calls.saveSupplier).not.toHaveBeenCalled();
    expect(box.textContent).toContain("Tick the products the minimum order, pack size and cost are for, or clear those boxes.");
  });

  it("keeps a yen cost as typed, since yen has no cents, and refuses cents for it", async () => {
    calls.saveSupplier.mockResolvedValue({ name: "Osaka", lead_time_days: 5, products: 1 });
    box.querySelector<HTMLInputElement>('input[name="product"]')!.checked = true;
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

describe("finding, skipping and clearing products", () => {
  const many = Array.from({ length: 12 }, (_, n) => ({ id: `p${n}`, product_title: n === 3 ? "Rye Loaf" : `Apron ${n}`, variant_title: "Default Title", sku: null, supplier: n === 3 ? "Mill" : null }));

  beforeEach(async () => {
    await act(async () => root.unmount());
    calls.stockSetup.mockResolvedValue({ suppliers: [], products: many });
    root = createRoot(box);
    await act(async () => root.render(createElement(StockSetup, { changed })));
    await act(async () => new Promise((done) => setTimeout(done, 0)));
  });

  const shown = () => [...box.querySelectorAll<HTMLElement>(".product-list label")].filter((l) => !l.hidden).length;
  const search = async (words: string) => {
    const input = box.querySelector<HTMLInputElement>('input[type="search"]')!;
    const set = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value")!.set!;
    await act(async () => {
      set.call(input, words);
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
  };

  it("narrows a long list and keeps what was ticked before", async () => {
    box.querySelector<HTMLInputElement>('input[value="p0"]')!.checked = true;
    await search("rye");
    expect(shown()).toBe(1);
    expect(new FormData(box.querySelector("form")!).getAll("product")).toEqual(["p0"]);
  });

  it("can be skipped to the next box", async () => {
    await press("Skip the product list");
    expect((document.activeElement as HTMLInputElement).name).toBe("moq");
  });

  it("takes the ticked products off their supplier", async () => {
    calls.clearSupplier.mockResolvedValue({ products: 1 });
    await press("Take the ticked products off their supplier");
    expect(box.textContent).toContain("Tick the products to take off their supplier first.");
    expect(calls.clearSupplier).not.toHaveBeenCalled();
    box.querySelector<HTMLInputElement>('input[value="p3"]')!.checked = true;
    await press("Take the ticked products off their supplier");
    expect(calls.clearSupplier).toHaveBeenCalledWith(["p3"]);
    expect(box.textContent).toContain("1 product taken off the supplier.");
  });

  it("hands a stock read to the page where the block will not stay", async () => {
    await act(async () => root.unmount());
    const read = vi.fn();
    root = createRoot(box);
    await act(async () => root.render(createElement(StockSetup, { changed, read })));
    await act(async () => new Promise((done) => setTimeout(done, 0)));
    calls.readStock.mockResolvedValue({ variants: 2, store: "Bakery" });
    await press("Read stock from the store");
    expect(read).toHaveBeenCalledWith("Read 2 products from Bakery. The plan is made.");
    expect(box.textContent).not.toContain("The plan is made.");
  });
});

describe("removing a supplier, and filling the form after a refusal", () => {
  it("leaves the keyboard with the suppliers, not at the top of the page", async () => {
    calls.removeSupplier.mockResolvedValue({ name: "Acme Goods", products: 1 });
    await press("Yes, remove it");
    expect(calls.removeSupplier).toHaveBeenCalledWith("Acme Goods");
    expect(document.activeElement?.textContent).toBe("Suppliers and lead times");
  });

  it("takes the last refusal away when the form is filled", async () => {
    await press("Save supplier");
    expect(box.textContent).toContain("Give the supplier a name.");
    await act(async () => box.querySelector<HTMLButtonElement>('button[aria-label="Change Acme Goods"]')!.click());
    expect(box.textContent).not.toContain("Give the supplier a name.");
    expect(box.querySelector("[aria-invalid]")).toBeNull();
  });
});

describe("changing a supplier from its record", () => {
  it("saves an unticked product as taken off, and leaves a new name alone", async () => {
    calls.saveSupplier.mockResolvedValue({ name: "Acme Goods", lead_time_days: 9, products: 0 });
    const change = () => act(async () => box.querySelector<HTMLButtonElement>('button[aria-label="Change Acme Goods"]')!.click());
    await change();
    box.querySelector<HTMLInputElement>('input[name="product"]')!.checked = false;
    await press("Save supplier");
    expect(calls.saveSupplier).toHaveBeenLastCalledWith({ name: "Acme Goods", lead_time_days: 9, products: [], remove_products: ["v1"] });
    expect(box.textContent).toContain("1 product no longer has this supplier.");
    await change();
    type("name", "Another");
    await press("Save supplier");
    expect(calls.saveSupplier.mock.calls.at(-1)![0]).not.toHaveProperty("remove_products");
  });
});

describe("taking the last product off its supplier", () => {
  it("leaves the keyboard on Save supplier, since the take-off button goes", async () => {
    calls.clearSupplier.mockResolvedValue({ products: 1 });
    box.querySelector<HTMLInputElement>('input[name="product"]')!.checked = true;
    await press("Take the ticked products off their supplier");
    expect(document.activeElement?.textContent).toBe("Save supplier");
  });
});

describe("adding a product to a supplier from its record", () => {
  const TWO = {
    suppliers: [{ name: "Flour Co", lead_time_days: 10 }],
    products: [
      { id: "v1", product_title: "Bread flour", variant_title: "Default Title", sku: null, supplier: "Flour Co", moq: 500, unit_cost_minor: 450, currency: "USD" },
      { id: "v3", product_title: "Sugar", variant_title: "Default Title", sku: null, supplier: null, moq: 1, unit_cost_minor: 90, currency: "USD" },
    ],
  };
  const tick = (id: string) => (box.querySelector<HTMLInputElement>(`input[value="${id}"]`)!.checked = true);
  const change = () => act(async () => box.querySelector<HTMLButtonElement>('button[aria-label="Change Flour Co"]')!.click());

  beforeEach(async () => {
    await act(async () => root.unmount());
    calls.stockSetup.mockResolvedValue(TWO);
    calls.saveSupplier.mockResolvedValue({ name: "Flour Co", lead_time_days: 10, products: 2 });
    root = createRoot(box);
    await act(async () => root.render(createElement(StockSetup, { changed })));
    await act(async () => new Promise((done) => setTimeout(done, 0)));
  });

  it("does not give the added product figures nobody typed", async () => {
    await change();
    tick("v3");
    await press("Save supplier");
    const sent = calls.saveSupplier.mock.calls.at(-1)![0];
    expect(sent.products).toEqual(["v1", "v3"]);
    for (const key of ["moq", "unit_cost_minor", "currency"]) expect(sent[key]).toBeUndefined();
    expect(box.textContent).toContain("The products you added were not given the minimum order and unit cost shown in the form.");
    // following the sentence adds to the supplier and takes nothing off: the name and lead time are back, and nothing else is ticked
    expect(box.querySelector<HTMLInputElement>('[name="name"]')!.value).toBe("Flour Co");
    expect(box.querySelector<HTMLInputElement>('[name="lead_time_days"]')!.value).toBe("10");
    tick("v3");
    type("moq", "30");
    await press("Save supplier");
    const again = calls.saveSupplier.mock.calls.at(-1)![0];
    expect(again.products).toEqual(["v3"]);
    expect(again.remove_products).toBeUndefined();
  });

  it("sends a figure that was retyped, for every ticked product", async () => {
    await change();
    tick("v3");
    type("moq", "600");
    await press("Save supplier");
    expect(calls.saveSupplier.mock.calls.at(-1)![0].moq).toBe(600);
  });

  it("forgets the record once its products are taken off", async () => {
    calls.clearSupplier.mockResolvedValue({ products: 1 });
    await change();
    await press("Take the ticked products off their supplier");
    type("name", "Flour Co");
    type("lead_time_days", "10");
    tick("v3");
    await press("Save supplier");
    const sent = calls.saveSupplier.mock.calls.at(-1)![0];
    expect(sent).not.toHaveProperty("remove_products");
    expect(sent).not.toHaveProperty("clear");
  });
});

describe("suppliers that could not be read", () => {
  it("can be asked for again without reloading the page", async () => {
    await act(async () => root.unmount());
    calls.stockSetup.mockReset();
    calls.stockSetup.mockRejectedValueOnce(new Error("Could not reach the server. Try again.")).mockResolvedValue(VIEW);
    root = createRoot(box);
    await act(async () => root.render(createElement(StockSetup, { changed })));
    await act(async () => new Promise((done) => setTimeout(done, 0)));
    expect(box.textContent).not.toContain("Suppliers and lead times");
    await press("Try again to load the suppliers");
    expect(box.textContent).toContain("Suppliers and lead times");
    expect([...box.querySelectorAll("button")].some((b) => b.textContent === "Try again to load the suppliers")).toBe(false);
  });
});
