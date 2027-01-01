// @vitest-environment jsdom
/** What the thirty second review round found on the dashboard, the Operations page and the platform forms. The server is a stand-in. */
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import Dashboard from "@/app/page";
import { OperationsPanel } from "@/components/operations/OperationsPanel";
import { PlatformSection } from "@/components/PlatformSection";
import { ApiError } from "@/lib/api";

const calls = vi.hoisted(() => ({
  me: vi.fn(), kpis: vi.fn(), connections: vi.fn(), runs: vi.fn(), tools: vi.fn(), connectTool: vi.fn(), disconnectTool: vi.fn(), shipments: vi.fn(), receipts: vi.fn(),
  ads: vi.fn(), comments: vi.fn(), disputes: vi.fn(), platforms: vi.fn(), connectPlatform: vi.fn(), replaceCredentials: vi.fn(), searchQueries: vi.fn(), storeDeliveries: vi.fn(),
}));
const account = vi.hoisted(() => ({ accountAction: vi.fn() }));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...calls } };
});
vi.mock("@/app/account-actions", () => account);
vi.mock("next/link", () => ({ default: (props: React.AnchorHTMLAttributes<HTMLAnchorElement>) => <a {...props} /> }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
globalThis.ResizeObserver ??= class {
  observe() {}
  unobserve() {}
  disconnect() {}
};

let root: Root;
let box: HTMLDivElement;

const TODAY = "2026-12-30";
const KPIS = { window_days: 7, metrics: [], catalog: {}, today: TODAY, last_synced_at: null, earlier_points: [], points: [], history_from: null, store_from: null, read_to: null, disconnected: [] };
const point = (day: string, metric = "orders", value = 3) => ({ observed_on: day, metric_key: metric, value_numeric: value, currency: null });
const link = (id: string, platform: string, status = "active") => ({ id, platform, external_account: `${id}.example`, display_name: null, status });

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.localStorage.setItem("apiKey", "test-key-0000000");
  for (const mock of [...Object.values(calls), account.accountAction]) mock.mockReset();
  calls.me.mockResolvedValue({ role: "admin", account: "Test account", slug: "test", downloads: true, reports_from: null });
  account.accountAction.mockResolvedValue({ state: "ok", role: "admin", downloads: true });
  calls.kpis.mockResolvedValue(KPIS);
  calls.connections.mockResolvedValue({ connections: [] });
  calls.runs.mockResolvedValue({ runs: [] });
  calls.tools.mockResolvedValue({ tools: [] });
  calls.shipments.mockResolvedValue({ shipments: [] });
  calls.receipts.mockResolvedValue({ receipts: [], skipped: [] });
  calls.ads.mockResolvedValue({ plan: null, daily: false, writes: [] });
  calls.comments.mockResolvedValue({ rules: {}, auto: false, done: [], queue: [] });
  calls.disputes.mockResolvedValue({ queue: [], others: [], stats: { total: 0, win_rate_pct: null, at_stake: {} }, evidence: {}, stores: [] });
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
const form = (name: string) => box.querySelector<HTMLFormElement>(`form[aria-label="${name}"]`)!;
const field = (of: HTMLFormElement, name: string) => of.elements.namedItem(name) as HTMLInputElement;
async function submit(of: HTMLFormElement, values: Record<string, string> = {}) {
  for (const [name, value] of Object.entries(values)) field(of, name).value = value;
  // as a press does: the keyboard is in the form when it is sent
  of.querySelector<HTMLButtonElement>('button[type="submit"]')?.focus();
  await act(async () => {
    of.requestSubmit();
  });
  await settle();
  await settle();
}
const text = () => box.textContent ?? "";

const TRACK = { tool: "track17", label: "17TRACK", does: "follows parcels", fields: [{ key: "key", label: "API key", secret: true, hint: "", optional: false }], connected: null };

describe("a tool connected or removed on Operations", () => {
  const typed = () => {
    field(form("Follow an order"), "order_id").value = "1098";
    field(form("Follow an order"), "tracking_number").value = "DEMO-TRACK-0098";
  };
  const kept = () => [field(form("Follow an order"), "order_id").value, field(form("Follow an order"), "tracking_number").value];

  it("leaves what is typed below it, and reads the lists again", async () => {
    calls.tools.mockResolvedValue({ tools: [TRACK] });
    calls.connectTool.mockResolvedValue({ account: "17TRACK" });
    await show(createElement(OperationsPanel));
    typed();
    const reads = calls.shipments.mock.calls.length;
    await submit(form("17TRACK"), { key: "k-123456789" });
    expect(text()).toContain("17TRACK is connected");
    expect(kept()).toEqual(["1098", "DEMO-TRACK-0098"]);
    expect(calls.shipments.mock.calls.length).toBeGreaterThan(reads);
    expect(calls.disputes.mock.calls.length).toBeGreaterThan(1);
    expect(calls.receipts.mock.calls.length).toBeGreaterThan(1);
    expect(calls.ads.mock.calls.length).toBeGreaterThan(1);
    expect(calls.comments.mock.calls.length).toBeGreaterThan(1);
  });

  it("leaves the keyboard and the typing where they are when the check fails", async () => {
    calls.tools.mockResolvedValue({ tools: [TRACK] });
    let fail: (err: unknown) => void = () => undefined;
    calls.connectTool.mockReturnValue(new Promise((_, reject) => (fail = reject)));
    await show(createElement(OperationsPanel));
    await submit(form("17TRACK"), { key: "k-123456789" });
    typed();
    const at = field(form("Follow an order"), "tracking_number");
    at.focus();
    await act(async () => fail(new ApiError(424, "17TRACK is busy or down, so nothing was saved. Try again in a moment.")));
    await settle();
    await settle();
    expect(text()).toContain("17TRACK is busy or down");
    expect(at.isConnected).toBe(true);
    expect(document.activeElement).toBe(at);
    expect(kept()).toEqual(["1098", "DEMO-TRACK-0098"]);
  });

  it("keeps an amount typed for the ad plan while the untouched boxes take the account's money", async () => {
    const tool = { ...TRACK, tool: "meta_ads", label: "Meta ads (write)" };
    calls.tools.mockResolvedValue({ tools: [tool] });
    calls.ads.mockResolvedValue({ plan: null, daily: false, writes: [] });
    calls.connectTool.mockResolvedValue({ account: "act_1" });
    await show(createElement(OperationsPanel));
    const amounts = () => [...form("Make an ad plan").querySelectorAll<HTMLInputElement>('input[inputmode="decimal"]')];
    const before = amounts().map((b) => b.value);
    amounts()[0].value = "77";
    calls.ads.mockResolvedValue({ plan: null, daily: false, writes: [], currency: "JPY", campaigns: [] });
    await submit(form("Meta ads (write)"), { key: "k-123456789" });
    expect(text()).toContain("(JPY)");
    expect(amounts()[0].value).toBe("77");
    expect(amounts()[1].value).not.toBe(before[1]);
  });
});

const marked = () => [...box.querySelectorAll('[aria-invalid="true"]')].map((b) => b.getAttribute("name"));

describe("a refused field is the one marked", () => {
  const harvest = {
    platform: "harvest",
    label: "Harvest",
    metrics: [],
    fields: [
      { key: "account_id", label: "Account id", secret: false, hint: "", optional: false },
      { key: "access_token", label: "Personal access token", secret: true, hint: "", optional: false },
    ],
  };
  async function connect(refusal: ApiError) {
    calls.platforms.mockResolvedValue({ platforms: [harvest] });
    calls.connectPlatform.mockRejectedValue(refusal);
    await show(<PlatformSection connections={[]} canKeep onChanged={async () => true} />);
    const chosen = box.querySelector("select")!;
    await act(async () => {
      chosen.value = "harvest";
      chosen.dispatchEvent(new Event("change", { bubbles: true }));
    });
    const of = box.querySelector("form")!;
    await submit(of, { "field-account_id": "12345x", "field-access_token": "token-123456" });
  }

  it("on a platform form, where the server names it", async () => {
    await connect(new ApiError(422, "account_id must be the numeric Harvest account id", ["account_id"]));
    expect(marked()).toEqual(["field-account_id"]);
    expect(document.activeElement?.getAttribute("name")).toBe("field-account_id");
  });

  it("and no box where the server names none", async () => {
    await connect(new ApiError(422, "Harvest did not accept that: there is no such thing. Check what you typed and try again."));
    expect(text()).toContain("there is no such thing");
    expect(marked()).toEqual([]);
  });

  it("on a tool's form, likewise", async () => {
    const dropbox = {
      tool: "dropbox", label: "Dropbox", does: "reads receipts", connected: null,
      fields: [
        { key: "app_secret", label: "App secret", secret: true, hint: "", optional: false },
        { key: "inbox_folder", label: "Folder to read", secret: false, hint: "", optional: false },
      ],
    };
    calls.tools.mockResolvedValue({ tools: [dropbox] });
    calls.connectTool.mockRejectedValue(new ApiError(422, "A Dropbox folder starts with /.", ["inbox_folder"]));
    await show(createElement(OperationsPanel));
    await submit(form("Dropbox"), { app_secret: "s-123456789", inbox_folder: "receipts" });
    expect(marked()).toEqual(["inbox_folder"]);
    calls.connectTool.mockRejectedValue(new ApiError(422, "Something about no box."));
    await submit(form("Dropbox"), { app_secret: "s-123456789", inbox_folder: "receipts" });
    expect(text()).toContain("Something about no box.");
    expect(marked()).toEqual([]);
  });
});

const header = () => box.querySelector(".sub")?.textContent ?? "";
const dashboard = () => show(createElement(Dashboard));

describe("a disconnected store beside another account that is still read", () => {
  const synced = new Date(Date.now() - 6 * 60_000).toISOString();

  it("is said in the header, and the other account's sync is not given as the sales'", async () => {
    calls.connections.mockResolvedValue({ connections: [link("shop", "shopify", "revoked"), link("erp", "odoo")] });
    calls.kpis.mockResolvedValue({ ...KPIS, last_synced_at: synced, points: [point("2026-12-28")] });
    await dashboard();
    expect(header()).toBe("Orders and sales as stored. The store is disconnected, so no new orders or sales are read. Other accounts: last sync 6 min ago.");
  });

  it("is said where there is nothing to show for the window", async () => {
    calls.connections.mockResolvedValue({ connections: [link("shop", "shopify", "revoked"), link("laz", "lazada", "revoked"), link("erp", "odoo")] });
    await dashboard();
    expect(header()).toContain("Every store is disconnected, so no new orders or sales are read.");
    expect(text()).toContain("No stored data for this window. Every store is disconnected, so no new orders or sales are read: widen the range or pick an earlier month to see the saved figures.");
  });

  it("leaves the header alone while a store is still read", async () => {
    calls.connections.mockResolvedValue({ connections: [link("shop", "shopify", "revoked"), link("laz", "lazada")] });
    calls.kpis.mockResolvedValue({ ...KPIS, last_synced_at: synced });
    await dashboard();
    expect(header()).toBe("Orders and sales as stored. Last sync 6 min ago.");
  });

  it("and another account that is disconnected is named over the platform figures", async () => {
    calls.connections.mockResolvedValue({ connections: [link("shop", "shopify"), link("ads", "meta", "revoked")] });
    calls.kpis.mockResolvedValue({ ...KPIS, catalog: { ad_spend: { label: "Ad spend", unit: "count", kind: "delta" } }, points: [point("2026-12-28"), point("2026-12-28", "ad_spend")] });
    await dashboard();
    expect(text()).toContain("ads.example is disconnected, so nothing new is read from it.");
  });
});

describe("a key that sees figures from a later month", () => {
  const limited = (from: string) => calls.me.mockResolvedValue({ role: "viewer", account: "Test account", slug: "test", reports_from: from });
  const view = (over: object) => window.sessionStorage.setItem("dashboard-view", JSON.stringify({ days: 7, selected: null, month: null, ...over }));

  it("is not told the stored figures begin at its own first day", async () => {
    limited("2026-11");
    view({ month: "2026-11" });
    calls.kpis.mockResolvedValue({ ...KPIS, window_days: 30, history_from: "2026-11-01", store_from: "2026-11-01", points: [point("2026-11-02")] });
    await dashboard();
    expect(text()).toContain("There is no change to show against October 2026: this key's figures start on 1 November 2026.");
    expect(text()).not.toContain("The stored figures begin");
  });

  it("is told that a longer window holds only part of it", async () => {
    limited("2026-11");
    view({ days: 90 });
    calls.kpis.mockResolvedValue({ ...KPIS, window_days: 90, history_from: "2026-11-01", store_from: "2026-11-01", points: [point("2026-11-02")] });
    await dashboard();
    expect(text()).toContain("The 90 days shown hold figures from 1 November 2026 on only, the first day this key sees.");
  });

  it("and so is anyone whose stored figures begin inside the window", async () => {
    view({ days: 90 });
    calls.kpis.mockResolvedValue({ ...KPIS, window_days: 90, history_from: "2026-11-15", store_from: "2026-11-15", points: [point("2026-11-16")] });
    await dashboard();
    expect(text()).toContain("The 90 days shown hold figures from 15 November 2026 on only, when the stored figures begin.");
  });

  it("is not told that of a window the figures fill", async () => {
    calls.kpis.mockResolvedValue({ ...KPIS, history_from: "2026-01-01", store_from: "2026-01-01", points: [point("2026-12-28")] });
    await dashboard();
    expect(text()).not.toContain("days shown hold figures");
  });
});
