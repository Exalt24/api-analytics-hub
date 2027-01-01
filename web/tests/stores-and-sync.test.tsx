// @vitest-environment jsdom
/**
 * Putting a store right, and reading the page about it afterwards: the token replaced or the store disconnected, the sync log naming its store, sales held in two
 * currencies, days with no sale, a store never synced, a monthly email that did not go out, and a plan that nobody has made yet. The server is a stand-in.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import Dashboard from "@/app/page";
import { AccessPanel } from "@/components/AccessPanel";
import { InventoryPanel } from "@/components/InventoryPanel";
import { MonthlyEmail } from "@/components/MonthlyEmail";
import { POLL_MS, SyncButton } from "@/components/SyncButton";
import type { KpiPoint } from "@/lib/api";
import { byDay, daysCsv, totals } from "@/lib/kpis";

const server = vi.hoisted(() => ({
  me: vi.fn(), kpis: vi.fn(), connections: vi.fn(), runs: vi.fn(), access: vi.fn(), connectStore: vi.fn(), replaceStoreToken: vi.fn(), disconnectStore: vi.fn(), mailSchedule: vi.fn(), syncNow: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...server } };
});
vi.mock("next/link", () => ({ default: (props: React.AnchorHTMLAttributes<HTMLAnchorElement>) => <a {...props} /> }));
const inventory = vi.hoisted(() => ({ accountAction: vi.fn(), loadPlanAction: vi.fn(), loadOrdersAction: vi.fn() }));
vi.mock("@/app/inventory/actions", () => ({
  ...inventory,
  addPromoAction: vi.fn(), createOrderAction: vi.fn(), downloadWorkbookAction: vi.fn(), exportOrderAction: vi.fn(), exportPurchaseOrdersAction: vi.fn(), recalculatePlanAction: vi.fn(), removePromoAction: vi.fn(),
}));
vi.mock("@/app/account-actions", () => ({ accountAction: inventory.accountAction }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  for (const mock of [...Object.values(server), ...Object.values(inventory)]) mock.mockReset();
  server.me.mockResolvedValue({ role: "admin", account: "Alpha Outfitters", slug: "alpha" });
  server.connections.mockResolvedValue({ connections: [] });
  server.runs.mockResolvedValue({ runs: [] });
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.restoreAllMocks();
});

const mount = async (node: React.ReactNode) => {
  await act(async () => root.render(node));
  await act(async () => undefined);
};
const named = (name: string) => [...host.querySelectorAll("button, summary")].find((b) => (b.getAttribute("aria-label") ?? b.textContent) === name || b.textContent === name) as HTMLElement | undefined;
const press = async (name: string) => {
  expect(named(name), name).toBeDefined();
  await act(async () => named(name)?.click());
};
const put = async (selector: string, value: string) =>
  act(async () => {
    const field = host.querySelector<HTMLInputElement>(selector);
    expect(field, selector).not.toBeNull();
    const proto = field instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, "value")?.set?.call(field, value);
    field?.dispatchEvent(new Event(field instanceof HTMLSelectElement ? "change" : "input", { bubbles: true }));
  });

const point = (day: string, metric: string, value: number, currency: string | null = null): KpiPoint => ({ observed_on: day, metric_key: metric, value_numeric: value, currency });
const day = (on: string, orders: number, gross: number, currency: string) => [point(on, "orders", orders), point(on, "gross_sales", gross, currency)];
const figures = (points: KpiPoint[], lastSynced: string | null = "2026-12-30T08:00:00Z") => ({ window_days: 7, metrics: ["orders"], today: "2026-12-30", last_synced_at: lastSynced, points, earlier_points: [] });
const connection = (id: string, name: string, status = "active") => ({ id, platform: "shopify", external_account: `${id}.myshopify.com`, display_name: name, status, token_expires_at: null });

describe("a store that was connected with the wrong token", () => {
  const store = { id: "c1", shop: "north.myshopify.com", name: null };
  const access = { portal_url: null, can_connect_store: true, can_add_client: false, keys: [], stores: [store] };

  it("is listed, and its token is replaced from the list", async () => {
    server.access.mockResolvedValue(access);
    server.replaceStoreToken.mockResolvedValue({ id: "c1" });
    await mount(<AccessPanel />);
    expect(host.querySelector('[aria-label="Connected stores"]')?.textContent).toContain("north.myshopify.com");
    await press("Replace token of north.myshopify.com");
    await press("Save token");
    expect(host.textContent).toContain("Paste the whole access token.");
    expect(server.replaceStoreToken).not.toHaveBeenCalled();
    await put('input[name="replace-c1"]', "shpat_the_right_one");
    await press("Save token");
    expect(server.replaceStoreToken).toHaveBeenCalledWith("c1", { access_token: "shpat_the_right_one" });
    expect(host.textContent).toContain("The token of north.myshopify.com is replaced. Press Sync now on the dashboard.");
  });

  it("is disconnected in two presses, and leaves the list", async () => {
    server.access.mockResolvedValueOnce(access).mockResolvedValue({ ...access, stores: [] });
    server.disconnectStore.mockResolvedValue({ figures_kept: false });
    await mount(<AccessPanel />);
    await press("Disconnect north.myshopify.com");
    expect(host.textContent).toContain("Figures already saved are kept.");
    await press("Yes, disconnect it: north.myshopify.com");
    expect(server.disconnectStore).toHaveBeenCalledWith("c1");
    expect(host.querySelector('[aria-label="Connected stores"]')).toBeNull();
  });

  it("says before the second press that draft orders may be cancelled, and after it how many were", async () => {
    server.access.mockResolvedValueOnce(access).mockResolvedValue({ ...access, stores: [] });
    server.disconnectStore.mockResolvedValue({ figures_kept: true, draft_lines_removed: 2, draft_orders_cancelled: 1 });
    await mount(<AccessPanel />);
    await press("Disconnect north.myshopify.com");
    expect(named("Yes, disconnect it: north.myshopify.com")?.closest("details")?.textContent).toContain(
      "Its products are taken off your draft purchase orders. A draft with nothing left on it is cancelled and cannot be reopened.");
    await press("Yes, disconnect it: north.myshopify.com");
    expect(host.textContent).toContain(
      "north.myshopify.com is disconnected. Its saved figures are kept. Its products were taken off your draft orders (lines: 2). Draft orders left with nothing on them and cancelled: 1.");
  });
});

describe("the dashboard with more than one store", () => {
  const both = [connection("c1", "North"), connection("c2", "South"), connection("c3", "Old", "revoked")];
  const run = (id: string, store: string, over: object = {}) => ({ id, connection_id: store, trigger: "manual", status: "succeeded", started_at: "2026-12-30T08:00:00Z", finished_at: null, rows_written: 1, api_calls: 1, throttle_waits: 0, error_code: null, error_detail: null, ...over });

  it("names the store of each sync, says a failure plainly, and narrows the log to the chosen store", async () => {
    server.connections.mockResolvedValue({ connections: both });
    server.kpis.mockResolvedValue(figures(day("2026-12-29", 1, 100, "USD")));
    server.runs.mockImplementation(async (id?: string) => ({
      runs: [run("r1", "c1"), run("r2", "c2", { status: "failed", error_code: "rate_limited", error_detail: "transport failure: ConnectError" })].filter((r) => !id || r.connection_id === id),
    }));
    await mount(<Dashboard />);
    const rows = () => [...host.querySelectorAll('[aria-label="Sync log, scrollable"] tbody tr')].map((r) => r.children[1]?.textContent);
    expect(rows()).toEqual(["North", "South"]);
    expect(host.textContent).toContain("The store could not be reached.");
    expect(host.textContent).not.toContain("transport failure");
    expect(host.textContent).toContain("Old (Shopify, disconnected)");
    expect(named("Sync all now")).toBeDefined();
    await put("header select", "c2");
    await act(async () => undefined);
    expect(server.runs).toHaveBeenLastCalledWith("c2");
    expect(rows()).toEqual(["South"]);
  });

  it("gives a partial sync's own reason, and keeps the buyer count line for a store that does not share them", async () => {
    server.connections.mockResolvedValue({ connections: both });
    server.kpis.mockResolvedValue(figures(day("2026-12-29", 1, 100, "USD")));
    server.runs.mockResolvedValue({ runs: [] });
    server.syncNow.mockResolvedValue({ queued_at: new Date().toISOString() });
    await mount(<SyncButton targets={[{ id: "c1", name: "North" }, { id: "c2", name: "South" }]} days={30} onFinished={() => undefined} />);
    const later = new Date(Date.now() + 60_000).toISOString();
    server.runs.mockImplementation(async (id?: string) => ({
      runs: [run("r1", "c1", { status: "partial", started_at: later, error_detail: "Only the days from 8 October 2026 were read." }), run("r2", "c2", { status: "partial", started_at: later })].filter((r) => r.connection_id === id),
    }));
    vi.useFakeTimers();
    await press("Sync all now");
    await act(async () => { await vi.advanceTimersByTimeAsync(POLL_MS * 2); });
    vi.useRealTimers();
    expect(host.textContent).toContain("North: Only the days from 8 October 2026 were read.");
    expect(host.textContent).toContain("Buyer counts are missing for South, since the store does not share them with this app.");
  });

  it("draws one sales chart for each currency, each with its own bars and its own money", async () => {
    server.kpis.mockResolvedValue(figures([...day("2026-12-29", 2, 108750, "USD"), ...day("2026-12-30", 1, 500, "EUR"), ...day("2026-12-30", 0, 0, "USD")]));
    await mount(<Dashboard />);
    const charts = [...host.querySelectorAll("figure.trend")].map((f) => [f.querySelector("figcaption")?.textContent, f.querySelector("svg")?.getAttribute("aria-label")]);
    expect(charts.slice(1)).toEqual([
      ["Gross sales (EUR), up to €5.00", "Gross sales (EUR) by day. Most: €5.00 on 2026-12-30."],
      ["Gross sales (USD), up to $1,087.50", "Gross sales (USD) by day. Most: $1,087.50 on 2026-12-29."],
    ]);
    expect(charts[0]?.[0]).toContain("Orders");
  });

  it("says a store not yet synced is not synced yet", async () => {
    server.kpis.mockResolvedValue(figures([], null));
    await mount(<Dashboard />);
    expect(host.querySelector(".sub")?.textContent).toBe("Orders and sales as stored. Not synced yet.");
  });

  it("says the store is disconnected over its saved figures, with when they were last read", async () => {
    vi.spyOn(Date, "now").mockReturnValue(Date.parse("2026-12-30T08:05:00Z"));
    server.connections.mockResolvedValue({ connections: [connection("c1", "Old", "revoked")] });
    server.kpis.mockResolvedValue(figures(day("2026-12-29", 1, 100, "USD")));
    await mount(<Dashboard />);
    expect(host.querySelector(".sub")?.textContent).toMatch(/^Orders and sales as stored\. Disconnected, so nothing new is read\. Last sync 5 ?min/);
  });
});

describe("figures with days that sold nothing", () => {
  const quiet = [point("2026-12-02", "orders", 0), point("2026-12-02", "gross_sales", 0, "USD"), point("2026-12-02", "customers", 0), point("2026-12-02", "avg_order_value", 5000, "USD")];
  const sold = [point("2026-12-01", "orders", 4), point("2026-12-01", "gross_sales", 20000, "USD"), point("2026-12-01", "customers", 4)];

  it("lists the day, counts it in the average, and keeps no order value an earlier sync left on it", () => {
    const rows = byDay([...sold, ...quiet]);
    expect(rows.map((r) => r.day)).toEqual(["2026-12-02", "2026-12-01"]);
    expect(rows[0].values.avg_order_value).toBeUndefined();
    expect(totals([...sold, ...quiet]).customers.value).toBe(2);
    expect(daysCsv(rows)).toContain("2026-12-02,0,0.00,,,,0,USD");
  });

  it("does not call one store's sales two currencies because the other store sold nothing", () => {
    const points = [...day("2026-12-01", 3, 900, "USD"), ...day("2026-12-01", 0, 0, "EUR")];
    expect(totals(points).gross_sales).toEqual({ value: 900, currency: "USD" });
    expect(byDay(points)[0].values.gross_sales).toMatchObject({ value_numeric: 900, currency: "USD" });
  });

  it("uses one sign for the zeros of a day on which neither currency sold, whatever order the figures arrive in", () => {
    const points = [...day("2026-12-01", 0, 0, "USD"), ...day("2026-12-01", 0, 0, "EUR"), point("2026-12-01", "refunds", 0, "EUR"), point("2026-12-01", "refunds", 0, "USD")];
    const [row] = byDay(points);
    expect([row.values.gross_sales?.currency, row.values.refunds?.currency]).toEqual(["EUR", "EUR"]);
  });

  it("gives each currency its own column in the CSV, as Reports does", () => {
    const points = [...day("2026-12-01", 3, 900, "USD"), ...day("2026-12-01", 1, 500, "EUR"), ...day("2026-12-02", 2, 700, "USD")];
    expect(daysCsv(byDay(points), "2026-12-02", points)).toBe(
      "day,orders,gross_sales_EUR,gross_sales_USD,refunds_EUR,refunds_USD,net_sales_EUR,net_sales_USD,customers,note\r\n" +
        "2026-12-02,2,,7.00,,,,,,today not complete\r\n" +
        "2026-12-01,4,5.00,9.00,,,,,,\r\n",
    );
  });
});

describe("the monthly email with two stores", () => {
  it("says what the message holds, and why the last one did not go out", async () => {
    const problem = "The November 2026 report did not go out on 2026-12-01: the mail server could not be reached or did not accept the message. The server tries again every day.";
    server.mailSchedule.mockResolvedValue({ available: true, mail_set: true, schedule: { email: "o@example.com", day_of_month: 1, enabled: true }, last_sent: null, stores: 2, problem });
    await mount(<MonthlyEmail apiKey="aah_admin_key_1" writer />);
    expect(host.textContent).toContain("The message holds one deck for each of the 2 stores.");
    expect(host.textContent).toContain(problem);
  });
});

describe("an account with no plan yet", () => {
  it("is not told to run a sync for it", async () => {
    inventory.accountAction.mockResolvedValue({ state: "ok", role: "admin" });
    inventory.loadPlanAction.mockResolvedValue({ ok: false, code: "no_plan", message: "none" });
    inventory.loadOrdersAction.mockResolvedValue({ ok: true, orders: [] });
    await mount(<InventoryPanel />);
    expect(host.textContent).toContain("Sync now on the dashboard reads orders and sales, not stock.");
    expect(host.textContent).not.toContain("Run a sync");
    expect(named("Check again")).toBeDefined();
  });
});
