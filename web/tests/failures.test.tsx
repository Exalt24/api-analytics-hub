// @vitest-environment jsdom
/**
 * What goes wrong on an ordinary day: an answer that is slow, lost or refused, a press made twice, and a reader who hears the page instead of seeing it.
 * The server is a stand-in.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import Dashboard from "@/app/page";
import { AccessPanel } from "@/components/AccessPanel";
import { InventoryPanel } from "@/components/InventoryPanel";
import { MonthlyEmail } from "@/components/MonthlyEmail";
import { SigningPanel } from "@/components/SigningPanel";
import { ApiError, type KpiPoint, type KpiResponse } from "@/lib/api";
import type { OrderView } from "@/lib/inventory/orders";
import type { LineView, PlanView } from "@/lib/inventory/view";

const server = vi.hoisted(() => ({
  me: vi.fn(), kpis: vi.fn(), connections: vi.fn(), runs: vi.fn(), signing: vi.fn(), createSigning: vi.fn(),
  access: vi.fn(), createKey: vi.fn(), mailSchedule: vi.fn(), syncNow: vi.fn(), revokeKey: vi.fn(), saveMailSchedule: vi.fn(), signingDocument: vi.fn(),
}));
const actions = vi.hoisted(() => ({
  accountAction: vi.fn(), loadPlanAction: vi.fn(), loadOrdersAction: vi.fn(), createOrderAction: vi.fn(), moveOrderAction: vi.fn(), receiveOrderAction: vi.fn(),
  setExpectedDateAction: vi.fn(), addPromoAction: vi.fn(), removePromoAction: vi.fn(), exportPurchaseOrdersAction: vi.fn(), exportOrderAction: vi.fn(),
  recalculatePlanAction: vi.fn(), downloadWorkbookAction: vi.fn(),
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

const line: LineView = {
  variantId: "v1", name: "Studio Tee", sku: "TEE-1", supplier: "Acme Goods", status: "ok", stockReadOn: "2026-11-24", available: 10, incoming: 0, velocity: 2, velocitySd: 0,
  countedDays: 20, outDays: 8, unknownDays: 0, windowDays: 28, trendRatio: null, revenue: "USD 1,000.00", coverDays: 5, forecastCoverDays: 5, stockoutDate: "2026-11-29", leadTimeDays: 9,
  safetyStock: 0, reorderPoint: 18, needsReorder: true, suggestedQty: 60, orderedSince: 0, receivedSince: 0, openSince: 0, revenueValue: 0, abcClass: "A", label: "best_seller",
  shortage: "cover_below_lead_time", inboundSource: "none", inboundExpectedOn: null, inboundLate: false,
};
const PROMO = { id: "p1", name: "Studio Tee", sku: "TEE-1", startsOn: "2026-12-01", endsOn: "2026-12-07", factor: 1.5, note: "fixture" };
const PLAN: PlanView = {
  tenantName: "Alpha Outfitters",
  asOf: "2026-11-24",
  summary: { variants: 1, shortages: 1, toReorder: 1, bestSellers: 1, rising: 0, slowMovers: 0 },
  lines: [line],
  alerts: [],
  orders: [{ supplier: "Acme Goods", leadTimeDays: 9, expectedOn: "2026-12-03", lines: [{ sku: "TEE-1", description: "Studio Tee", quantity: 60 }], total: null, linesWithoutCost: 1 }],
  promos: [PROMO],
};
const ORDER = {
  id: "o1", supplier: "Borealis", status: "ordered", currency: "USD", leadTimeDays: 9, planAsOf: "2026-11-24", orderedOn: "2026-11-24", expectedOn: "2026-12-03", confirmedOn: null,
  shippedOn: null, closedOn: null, note: null, createdBy: "admin", lines: [{ id: 7, sku: "SOCK", description: "Wool Sock", ordered: 100, received: 0, open: 100, overReceived: false }],
  openUnits: 100, total: null, linesWithoutCost: 0, late: false, nextStatuses: ["confirmed"], canReceive: true,
} as unknown as OrderView;

const point = (day: string, value: number): KpiPoint => ({ observed_on: day, metric_key: "orders", value_numeric: value, currency: null });
const answer = (day: string, value: number): KpiResponse => ({ window_days: 7, metrics: ["orders"], today: "2026-12-30", last_synced_at: null, points: [point(day, value)], earlier_points: [] });

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  for (const mock of [...Object.values(server), ...Object.values(actions)]) mock.mockReset();
  server.me.mockResolvedValue({ role: "admin", account: "Alpha Outfitters", slug: "alpha" });
  server.connections.mockResolvedValue({ connections: [] });
  server.runs.mockResolvedValue({ runs: [] });
  server.mailSchedule.mockResolvedValue({ available: true, mail_set: true, schedule: null, last_sent: null });
  actions.accountAction.mockResolvedValue({ state: "ok", role: "admin" });
  actions.loadPlanAction.mockResolvedValue({ ok: true, plan: PLAN });
  actions.loadOrdersAction.mockResolvedValue({ ok: true, orders: [ORDER] });
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  document.getElementById("announcer")?.remove();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

const settle = () => act(async () => undefined);
const mount = async (node: React.ReactNode) => {
  await act(async () => root.render(node));
  await settle();
};
const named = (name: string) => [...host.querySelectorAll("button")].find((b) => (b.getAttribute("aria-label") ?? b.textContent) === name || b.textContent === name);
const press = async (name: string) => {
  expect(named(name), name).toBeDefined();
  await act(async () => named(name)?.click());
  await settle();
};
const put = async (selector: string, value: string) =>
  act(async () => {
    const field = host.querySelector<HTMLInputElement>(selector);
    expect(field, selector).not.toBeNull();
    const proto = field instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, "value")?.set?.call(field, value);
    field?.dispatchEvent(new Event(field instanceof HTMLSelectElement ? "change" : "input", { bubbles: true }));
  });
const month = () => [...host.querySelectorAll("label")].find((l) => l.textContent?.startsWith("Month"))?.querySelector("select") as HTMLSelectElement;
const chooseMonth = async (at: number) => {
  const value = [...month().options].map((o) => o.value).filter(Boolean)[at] as string;
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")?.set?.call(month(), value);
    month().dispatchEvent(new Event("change", { bubbles: true }));
  });
  return value;
};
const spoken = () => document.getElementById("announcer")?.textContent;
const wait = (ms: number) => act(async () => new Promise((resolve) => setTimeout(resolve, ms)));
const refusedBox = (selector: string) => {
  const box = host.querySelector<HTMLInputElement>(selector) as HTMLInputElement;
  return [box.getAttribute("aria-invalid"), host.querySelector(`#${box.getAttribute("aria-describedby")}`)?.textContent, document.activeElement === box];
};

describe("figures of another period", () => {
  it("leave the page, and the CSV with them, until the chosen month's own answer is in, which is then said aloud", async () => {
    // the months on offer count back from the clock, so it is held on the day the stand-in answers for
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-12-30T09:00:00Z"));
    server.kpis.mockResolvedValue(answer("2026-12-29", 133));
    await mount(<Dashboard />);
    expect(host.textContent).toContain("133");
    expect(named("Download CSV")).toBeDefined();
    let arrive: (value: KpiResponse) => void = () => undefined;
    server.kpis.mockReturnValue(new Promise<KpiResponse>((resolve) => (arrive = resolve)));
    await chooseMonth(1);
    expect(host.textContent).not.toContain("133");
    expect(named("Download CSV")).toBeUndefined();
    expect(host.textContent).toContain("Loading the stored figures");
    await act(async () => arrive({ ...answer("2026-11-02", 0), points: [] }));
    await wait(80);
    expect(spoken()).toBe("No stored data for November 2026.");
  });

  it("are announced with the period they are of when they arrive", async () => {
    server.kpis.mockResolvedValue(answer("2026-12-29", 3));
    await mount(<Dashboard />);
    await wait(80);
    expect(spoken()).toBe("Figures loaded for the last 7 days.");
  });
});

describe("a key that could not be checked", () => {
  it("is checked again once the server answers, so a viewer is not offered a sync", async () => {
    server.me.mockRejectedValueOnce(new TypeError("offline")).mockResolvedValue({ role: "viewer", account: "Alpha Outfitters" });
    server.kpis.mockRejectedValueOnce(new TypeError("offline")).mockResolvedValue(answer("2026-12-29", 3));
    await mount(<Dashboard />);
    expect(host.textContent).toContain("It could not be checked yet.");
    await press("Try again");
    await settle();
    expect(host.textContent).toContain("Your role: viewer.");
    expect(host.textContent).not.toContain("Sync now");
  });
});

describe("a reply that never arrives", () => {
  it("reads the signing requests again and says to look before making another", async () => {
    server.signing.mockResolvedValueOnce({ requests: [] }).mockResolvedValue({
      requests: [{ id: "r1", document_name: "Agreement.pdf", signer_name: "Ana", signer_email: "ana@example.com", status: "pending", created_at: "2026-12-30T01:00:00Z", expires_at: "2027-01-02T01:00:00Z", client_link: null }],
    });
    server.createSigning.mockRejectedValue(new TypeError("reply lost"));
    await mount(<SigningPanel />);
    const file = new File(["text"], "Agreement.pdf");
    Object.defineProperty(file, "arrayBuffer", { value: async () => new TextEncoder().encode("text").buffer });
    Object.defineProperty(host.querySelector('input[name="file"]') as HTMLInputElement, "files", { value: [file] });
    await put('input[name="name"]', "Ana");
    await put('input[name="email"]', "ana@example.com");
    await press("Create signing request");
    await settle();
    expect(host.textContent).toContain("the request may have been made. Pressing the button again with the same boxes will not make it twice.");
    expect(host.querySelector(".signing-list")?.textContent).toContain("Agreement.pdf");
  });

  const ACCESS = { portal_url: null, can_connect_store: true, can_add_client: true, keys: [{ id: "k1", label: "owner", role: "admin", created_at: "2026-12-01T00:00:00Z", revoked_at: null, current: true }] };

  it("reads the keys again and says the key may exist", async () => {
    server.access.mockResolvedValueOnce(ACCESS).mockResolvedValue({ ...ACCESS, keys: [...ACCESS.keys, { id: "k2", label: "Ben", role: "viewer", created_at: "2026-12-30T00:00:00Z", revoked_at: null, current: false }] });
    server.createKey.mockRejectedValue(new ApiError(0, "The server took too long to answer. Try again."));
    await mount(<AccessPanel />);
    await put('input[name="label"]', "Ben");
    await press("Make key");
    await settle();
    expect(host.textContent).toContain("the key may have been made. If it is in the list, revoke it");
    expect(host.textContent).toContain("Ben (Viewer)");
  });

  it("keeps a new key on screen when the list cannot be read afterwards, and through Try again", async () => {
    server.access.mockResolvedValueOnce(ACCESS).mockRejectedValue(new TypeError("offline"));
    server.createKey.mockResolvedValue({ key: "aah_shown_once", label: "Ben", role: "viewer" });
    await mount(<AccessPanel />);
    await put('input[name="label"]', "Ben");
    await press("Make key");
    await settle();
    expect(host.textContent).toContain("aah_shown_once");
    expect(host.textContent).toContain("Done, but the list could not be read again.");
    await press("Try again");
    expect(host.textContent).toContain("aah_shown_once");
  });
});

describe("a box that is refused on the Access page", () => {
  it("has the sentence under it, is marked, tied to it and focused, with nothing to try again", async () => {
    server.access.mockResolvedValue({ portal_url: null, can_connect_store: true, can_add_client: true, keys: [] });
    await mount(<AccessPanel />);
    for (const [button, box, words] of [
      ["Make key", 'input[name="label"]', "Say who the key is for."],
      ["Connect store", 'input[name="shop"]', "Give the store's myshopify.com address."],
      ["Add client", 'input[name="client"]', "Type the client's name."],
    ] as const) {
      await press(button);
      expect(refusedBox(box), button).toEqual(["true", words, true]);
      expect(host.querySelector(box)?.closest(".field-box")?.querySelector('[role="alert"]')?.textContent).toBe(words);
      expect(named("Try again")).toBeUndefined();
    }
  });
});

describe("the monthly email that cannot be read", () => {
  it("keeps its heading, says so and tries again", async () => {
    server.mailSchedule.mockRejectedValueOnce(new ApiError(500, "boom")).mockResolvedValue({ available: true, mail_set: true, schedule: null, last_sent: null });
    await mount(<MonthlyEmail apiKey="aah_admin_key_1" writer />);
    expect(host.textContent).toContain("Monthly email");
    expect(host.textContent).toContain("The monthly email could not be loaded.");
    await press("Try again to load the monthly email");
    expect(host.querySelector('input[name="email"]')).not.toBeNull();
  });
});

describe("the inventory page when things fail", () => {
  it("offers no new order until the purchase orders are known, and says they could not be loaded", async () => {
    actions.loadOrdersAction.mockRejectedValueOnce(new TypeError("offline")).mockResolvedValue({ ok: true, orders: [] });
    await mount(<InventoryPanel />);
    expect(host.textContent).toContain("The orders could not be loaded, so no new order is offered.");
    expect(named("Create order for Acme Goods")).toBeUndefined();
    await press("Try again to load the purchase orders");
    expect(named("Create order for Acme Goods")).toBeDefined();
  });

  it("keeps the failed first read and its Try again on screen when Escape is pressed, since nothing else is there", async () => {
    actions.loadPlanAction.mockResolvedValue({ ok: false, code: "failed", message: "The plan could not be read. Try again." });
    await mount(<InventoryPanel />);
    expect(named("Dismiss")).toBeUndefined();
    await act(async () => window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" })));
    expect(host.textContent).toContain("The plan could not be read.");
    expect(named("Try again")).toBeDefined();
  });

  it("sends one removal for a double click", async () => {
    actions.removePromoAction.mockReturnValue(new Promise(() => undefined));
    await mount(<InventoryPanel />);
    const remove = "Remove promotion: Studio Tee (TEE-1), factor 1.5, 2026-12-01 to 2026-12-07";
    await press(remove);
    await press(remove);
    expect(actions.removePromoAction).toHaveBeenCalledTimes(1);
  });

  it("keeps Undo until the promotion is back, and takes an entry already there as back", async () => {
    actions.removePromoAction.mockResolvedValue({ ok: true, promoId: "p1" });
    actions.addPromoAction
      .mockRejectedValueOnce(new TypeError("offline"))
      .mockResolvedValueOnce({ ok: false, code: "failed", message: "The request failed. Try again." })
      .mockResolvedValue({ ok: false, code: "duplicate", message: "That promotion is already entered." });
    await mount(<InventoryPanel />);
    await press("Remove promotion: Studio Tee (TEE-1), factor 1.5, 2026-12-01 to 2026-12-07");
    await press("Undo");
    expect(host.textContent).toContain("The promotion may not be back yet.");
    await press("Undo");
    expect(host.textContent).toContain("The promotion is not back yet.");
    await press("Undo");
    expect(host.textContent).toContain("Promotion put back.");
    expect(named("Undo")).toBeUndefined();
  });

  it("empties the promotion form once it is saved", async () => {
    actions.addPromoAction.mockResolvedValue({ ok: true, promoId: "p2" });
    await mount(<InventoryPanel />);
    await put('input[name="startsOn"]', "2026-12-10");
    await put('input[name="endsOn"]', "2026-12-12");
    await put('input[name="factor"]', "2");
    await press("Save promotion");
    expect([...host.querySelectorAll<HTMLInputElement>(".inv-form input[name]")].filter((i) => ["startsOn", "endsOn", "factor"].includes(i.name)).map((i) => i.value)).toEqual(["", "", "1.5"]);
  });

  it("says a refused receipt in red and marks and focuses the box it is about", async () => {
    await mount(<InventoryPanel />);
    await put('input[aria-label="Received for SOCK"]', "abc");
    await press("Record receipt");
    expect(refusedBox('input[aria-label="Received for SOCK"]')).toEqual(["true", "Enter a whole quantity above 0 on at least one line.", true]);
    expect(host.querySelector('[data-testid="order-o1"] [role="alert"]')?.className).toContain("bad");
  });

  it("says the same refused receipt again as a new line, so it is read out again", async () => {
    await mount(<InventoryPanel />);
    await put('input[aria-label="Received for SOCK"]', "0");
    await press("Record receipt");
    const first = host.querySelector('[data-testid="order-o1"] [role="alert"]');
    await press("Record receipt");
    const second = host.querySelector('[data-testid="order-o1"] [role="alert"]');
    expect(second?.textContent).toBe(first?.textContent);
    expect(second).not.toBe(first);
  });

  it("gives a stopped file's request up", async () => {
    let signal: AbortSignal | undefined;
    actions.exportPurchaseOrdersAction.mockImplementation((_raw: unknown, stop: AbortSignal) => {
      signal = stop;
      return new Promise(() => undefined);
    });
    await mount(<InventoryPanel />);
    await press("CSV for Acme Goods");
    expect(signal?.aborted).toBe(false);
    await press("Stop");
    expect(signal?.aborted).toBe(true);
  });

  it("says the number of variants Find leaves in a live region", async () => {
    await mount(<InventoryPanel />);
    await put('input[type="search"]', "zzz");
    await act(async () => await new Promise((done) => setTimeout(done, 60)));
    expect(document.getElementById("announcer")?.textContent).toBe("0 of 1 variants");
  });
});

describe("every table", () => {
  it("starts each row with its header", async () => {
    server.kpis.mockResolvedValue(answer("2026-12-29", 3));
    server.runs.mockResolvedValue({ runs: [{ id: "s1", connection_id: "c1", trigger: "manual", status: "ok", started_at: "2026-12-30T01:00:00Z", finished_at: null, rows_written: 1, api_calls: 1, throttle_waits: 0, error_detail: null }] });
    for (const [page, tables] of [[<Dashboard key="d" />, 2], [<InventoryPanel key="i" />, 3]] as const) {
      await mount(page);
      await settle();
      const rows = [...host.querySelectorAll("tbody tr")];
      expect(host.querySelectorAll("tbody")).toHaveLength(tables);
      for (const row of rows) expect(row.firstElementChild?.matches('th[scope="row"]'), row.textContent ?? "").toBe(true);
    }
  });
});

describe("every control that has a spoken name of its own", () => {
  it("has the words written on it inside that name, on every page", async () => {
    server.kpis.mockResolvedValue(answer("2026-12-29", 3));
    server.signing.mockResolvedValue({ requests: [{ id: "r1", document_name: "A.pdf", signer_name: "Ana", signer_email: "a@example.com", status: "pending", created_at: "2026-12-30T01:00:00Z", expires_at: "2027-01-02T01:00:00Z", client_link: "https://a.example/sign/r1" }, { id: "r2", document_name: "B.pdf", signer_name: "Ben", signer_email: "b@example.com", status: "signed", created_at: "2026-12-30T01:00:00Z", expires_at: "2027-01-02T01:00:00Z", client_link: null }] });
    server.access.mockResolvedValue({ portal_url: "https://a.example/", can_connect_store: true, can_add_client: true, keys: [{ id: "k2", label: "Ana", role: "viewer", created_at: "2026-12-01T00:00:00Z", revoked_at: null, current: false }] });
    server.mailSchedule.mockRejectedValue(new TypeError("offline"));
    let seen = 0;
    for (const page of [<Dashboard key="d" />, <InventoryPanel key="i" />, <SigningPanel key="s" />, <AccessPanel key="a" />, <MonthlyEmail key="m" apiKey="aah_admin_key_1" writer />]) {
      await mount(page);
      await settle();
      for (const control of host.querySelectorAll("button[aria-label], summary[aria-label], a[aria-label]")) {
        const written = (control.textContent ?? "").replace(/[^\p{L}\p{N} ]/gu, "").trim().toLowerCase();
        // marks are left out of both sides: "Yes, remove it: a.pdf" holds the words "Yes, remove it"
        const name = (control.getAttribute("aria-label") ?? "").replace(/[^\p{L}\p{N} ]/gu, "").toLowerCase();
        seen += 1;
        expect(name, `"${written}" is not in "${name}"`).toContain(written);
      }
    }
    expect(seen).toBeGreaterThan(10);
  });
});

/** A reply the test lets through when it likes. */
function held<T>(mock: ReturnType<typeof vi.fn>): (value: T) => Promise<void> {
  let release: (value: T) => void = () => undefined;
  mock.mockImplementation(() => new Promise<T>((resolve) => (release = resolve)));
  return async (value: T) => {
    await act(async () => release(value));
    await settle();
  };
}
const useKey = async (key: string) => {
  await press("Add another key");
  await put('input[aria-label="API key"]', key);
  await press("Use key");
};
const ACCESS = { portal_url: null, can_connect_store: true, can_add_client: true, keys: [{ id: "k2", label: "Ana", role: "viewer", created_at: "2026-12-02T00:00:00Z", revoked_at: null, current: false }] };
const REQUEST = { id: "r1", document_name: "Agreement.pdf", signer_name: "Ana", signer_email: "ana@example.com", status: "pending", created_at: "2026-12-30T01:00:00Z", expires_at: "2027-01-02T01:00:00Z", client_link: null };
const chooseFile = async (read: () => Promise<ArrayBuffer>) => {
  const file = new File(["text"], "Agreement.pdf");
  Object.defineProperty(file, "arrayBuffer", { value: read });
  Object.defineProperty(host.querySelector('input[name="file"]') as HTMLInputElement, "files", { value: [file], configurable: true });
  await put('input[name="name"]', "Ana");
  await put('input[name="email"]', "ana@example.com");
};

describe("an answer that arrives after a change of account", () => {
  it("shows no key of the first account on the second one's page", async () => {
    server.access.mockResolvedValue(ACCESS);
    const release = held(server.createKey);
    await mount(<AccessPanel />);
    await put('input[name="label"]', "Ben");
    await press("Make key");
    await useKey("aah_second_key_1");
    await release({ key: "aah_first_accounts_key", label: "Ben", role: "viewer" });
    expect(host.textContent).not.toContain("aah_first_accounts_key");
    expect(named("Make key")?.getAttribute("aria-disabled")).toBeNull();
  });

  it("does not say a signing request was made under the second account", async () => {
    server.signing.mockResolvedValue({ requests: [] });
    const release = held(server.createSigning);
    await mount(<SigningPanel />);
    await chooseFile(async () => new TextEncoder().encode("text").buffer as ArrayBuffer);
    await press("Create signing request");
    await useKey("aah_second_key_1");
    await release(REQUEST);
    expect(host.textContent).not.toContain("Request made for");
  });

  it("says nothing of a promotion on a signed out inventory page", async () => {
    const release = held(actions.addPromoAction);
    await mount(<InventoryPanel />);
    await put('input[name="startsOn"]', "2026-12-10");
    await put('input[name="endsOn"]', "2026-12-12");
    await put('input[name="factor"]', "2");
    await press("Save promotion");
    await press("Sign out");
    await release({ ok: true, promoId: "p2" });
    expect(host.textContent).not.toContain("Promotion saved.");
    expect(named("Undo")).toBeUndefined();
  });
});

describe("a part that cannot be read", () => {
  it("leaves the figures on the dashboard when only the sync log fails", async () => {
    server.kpis.mockResolvedValue(answer("2026-12-29", 133));
    server.runs.mockRejectedValue(new ApiError(500, "boom"));
    await mount(<Dashboard />);
    expect(host.textContent).toContain("133");
    expect(named("Download CSV")).toBeDefined();
    expect(host.textContent).toContain("The sync log could not be loaded.");
    expect(named("Try again to load the sync log")).toBeDefined();
  });

  it("keeps the inventory page, and what was typed on it, when reading the plan again fails", async () => {
    actions.addPromoAction.mockResolvedValue({ ok: true, promoId: "p2" });
    await mount(<InventoryPanel />);
    await put('input[aria-label="Received for SOCK"]', "7");
    actions.loadPlanAction.mockResolvedValue({ ok: false, code: "failed", message: "The plan could not be read. Try again." });
    await put('input[name="startsOn"]', "2026-12-10");
    await put('input[name="endsOn"]', "2026-12-12");
    await put('input[name="factor"]', "2");
    await press("Save promotion");
    expect(host.textContent).toContain("What is below was read earlier and may be out of date.");
    expect(host.querySelector<HTMLInputElement>('input[aria-label="Received for SOCK"]')?.value).toBe("7");
    expect(host.querySelector("[data-testid=plan-date]")).not.toBeNull();
  });

  it("says a file saved again since it was chosen has to be chosen again, and that nothing was sent", async () => {
    server.signing.mockResolvedValue({ requests: [] });
    await mount(<SigningPanel />);
    await chooseFile(async () => {
      throw new DOMException("changed on disk", "NotReadableError");
    });
    await press("Create signing request");
    expect(host.textContent).toContain("That file changed or could not be read. Choose it again.");
    expect(host.textContent).not.toContain("the request may have been made");
    expect(server.createSigning).not.toHaveBeenCalled();
  });
});

describe("a slow reply", () => {
  it("is waited for in words after a press, and two presses on a download save one file", async () => {
    server.access.mockResolvedValue(ACCESS);
    server.createKey.mockImplementation(() => new Promise(() => undefined));
    await mount(<AccessPanel />);
    await put('input[name="label"]', "Ben");
    await press("Make key");
    expect(host.querySelector(".waiting")?.textContent).toContain("Making the key.");
    act(() => root.unmount());
    root = createRoot(host);

    server.signing.mockResolvedValue({ requests: [REQUEST] });
    server.signingDocument.mockImplementation(() => new Promise(() => undefined));
    await mount(<SigningPanel />);
    await press("Download document Agreement.pdf, sent to Ana");
    await press("Download document Agreement.pdf, sent to Ana");
    expect(server.signingDocument).toHaveBeenCalledTimes(1);
    expect(host.querySelector(".signing-list .waiting")?.textContent).toContain("Getting the document.");
  });

  it("is said while a key is revoked, a promotion removed and the monthly email saved", async () => {
    server.access.mockResolvedValue(ACCESS);
    server.revokeKey.mockImplementation(() => new Promise(() => undefined));
    await mount(<AccessPanel />);
    await press("Yes, revoke it");
    expect(host.querySelector(".waiting")?.textContent).toContain("Revoking the key.");
    act(() => root.unmount());
    root = createRoot(host);

    actions.removePromoAction.mockImplementation(() => new Promise(() => undefined));
    await mount(<InventoryPanel />);
    await press("Remove promotion: Studio Tee (TEE-1), factor 1.5, 2026-12-01 to 2026-12-07");
    expect(host.textContent).toContain("Removing the promotion.");
    act(() => root.unmount());
    root = createRoot(host);

    server.saveMailSchedule.mockImplementation(() => new Promise(() => undefined));
    await mount(<MonthlyEmail apiKey="aah_admin_key_1" writer />);
    await put('input[name="email"]', "owner@example.com");
    await press("Save email");
    expect(host.querySelector(".waiting")?.textContent).toContain("Saving.");
  });
});

describe("a dashboard left open", () => {
  it("goes on counting the age of the last sync", async () => {
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval", "Date"] });
    vi.setSystemTime(new Date("2026-12-30T09:00:00Z"));
    server.kpis.mockResolvedValue({ ...answer("2026-12-29", 133), last_synced_at: "2026-12-30T08:47:00Z" });
    await mount(<Dashboard />);
    expect(host.textContent).toContain("Last sync 13 min ago.");
    await act(async () => vi.advanceTimersByTimeAsync(5 * 3_600_000));
    expect(host.textContent).toContain("Last sync 5 h ago.");
  });
});

describe("one list that cannot be read", () => {
  it("takes no figure off the dashboard", async () => {
    server.kpis.mockResolvedValue(answer("2026-12-29", 133));
    server.connections.mockRejectedValue(new ApiError(500, "boom"));
    await mount(<Dashboard />);
    expect(host.textContent).toContain("133");
    expect(host.textContent).toContain("The connection list could not be loaded.");
    expect(host.textContent).not.toContain("could not be loaded.The daily");
    expect(host.textContent).not.toContain("No store is connected");
  });
});

describe("a store chosen before the connection list failed", () => {
  it("stays chosen, is not shown as all of them, and the list can be read again", async () => {
    window.sessionStorage.setItem("dashboard-view", JSON.stringify({ days: 7, selected: "c-1", month: null }));
    server.kpis.mockResolvedValue(answer("2026-12-29", 133));
    server.connections.mockRejectedValueOnce(new ApiError(500, "boom")).mockResolvedValue({ connections: [{ id: "c-1", platform: "shopify", external_account: "alpha.myshopify.com", display_name: "Alpha store", status: "active", token_expires_at: null }] });
    await mount(<Dashboard />);
    const box = () => host.querySelector("select") as HTMLSelectElement;
    expect(box().value).toBe("c-1");
    expect(box().selectedOptions[0].textContent).toContain("name not loaded");
    await press("Try again");
    expect(box().selectedOptions[0].textContent).toContain("Alpha store");
    expect(host.textContent).not.toContain("could not be loaded.");
  });
});

describe("a month kept from before the twelve listed ones", () => {
  it("is still the one the month box names", async () => {
    window.sessionStorage.setItem("dashboard-view", JSON.stringify({ days: 7, selected: null, month: "2024-03" }));
    server.kpis.mockResolvedValue(answer("2024-03-31", 133));
    server.connections.mockResolvedValue({ connections: [] });
    await mount(<Dashboard />);
    const box = () => Array.from(host.querySelectorAll("label")).find((l) => l.textContent?.startsWith("Month"))?.querySelector("select") as HTMLSelectElement;
    expect(box().value).toBe("2024-03");
  });
});

describe("a copy", () => {
  it.each([
    ["works", async () => undefined, "Copied."],
    ["is refused", async () => Promise.reject(new Error("denied")), "Copy failed. Select the text and copy it."],
  ])("that %s is said beside its button", async (_name, writeText, words) => {
    vi.stubGlobal("navigator", { ...window.navigator, clipboard: { writeText } });
    server.access.mockResolvedValue({ keys: [], portal_url: "https://alpha.example.test", can_connect_store: false, can_add_client: false });
    await mount(<AccessPanel />);
    await press("Copy the portal address");
    expect(named("Copy the portal address")?.parentElement?.textContent).toContain(words);
    vi.unstubAllGlobals();
  });
});
