// @vitest-environment jsdom
/** A key without downloads is offered no file to take: on the dashboard, the inventory, report and signing pages. The servers are stand-ins. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import Dashboard from "@/app/page";
import { InventoryPanel } from "@/components/InventoryPanel";
import { ReportsPanel } from "@/components/ReportsPanel";
import { SigningPanel } from "@/components/SigningPanel";
import type { OrderView } from "@/lib/inventory/orders";
import type { PlanView } from "@/lib/inventory/view";

const server = vi.hoisted(() => ({ me: vi.fn(), kpis: vi.fn(), connections: vi.fn(), runs: vi.fn(), signing: vi.fn(), mailSchedule: vi.fn() }));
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
vi.mock("@/app/reports/actions", () => ({ exportCsvAction: vi.fn(), exportXlsxAction: vi.fn(), exportPdfAction: vi.fn(), createUploadUrlAction: vi.fn() }));
vi.mock("next/link", () => ({ default: (props: React.AnchorHTMLAttributes<HTMLAnchorElement>) => <a {...props} /> }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
// the export form measures its switch, and jsdom has nothing to measure with
globalThis.ResizeObserver ??= class {
  observe() {}
  unobserve() {}
  disconnect() {}
};

const PLAN: PlanView = {
  tenantName: "Alpha Outfitters",
  asOf: "2026-11-24",
  summary: { variants: 0, shortages: 0, toReorder: 1, bestSellers: 0, rising: 0, slowMovers: 0 },
  lines: [],
  alerts: [],
  orders: [{ supplier: "Acme Goods", leadTimeDays: 9, expectedOn: "2026-12-03", lines: [{ sku: "TEE-1", description: "Studio Tee", quantity: 60 }], total: null, linesWithoutCost: 1 }],
  promos: [],
};
const ORDER = {
  id: "o1", supplier: "Borealis", status: "ordered", currency: "USD", leadTimeDays: 9, planAsOf: "2026-11-24", orderedOn: "2026-11-24", expectedOn: "2026-12-03", confirmedOn: null,
  shippedOn: null, closedOn: null, note: null, createdBy: "admin", lines: [{ id: 7, sku: "SOCK", description: "Wool Sock", ordered: 100, received: 0, open: 100, overReceived: false }],
  openUnits: 100, total: null, linesWithoutCost: 0, late: false, nextStatuses: ["confirmed"], canReceive: true,
} as unknown as OrderView;
const SIGNED = { id: "s1", document_name: "terms.pdf", signer_name: "Ana", signer_email: "ana@example.com", status: "signed", created_at: "2026-12-01T00:00:00Z", expires_at: "2026-12-04T00:00:00Z", signed_at: "2026-12-02T00:00:00Z", client_link: null };
const FIGURES = {
  window_days: 7, metrics: ["orders"], today: "2026-12-30", last_synced_at: null, earlier_points: [],
  catalog: { ad_spend: { label: "Ad spend", unit: "count", kind: "delta" } },
  points: [{ observed_on: "2026-12-29", metric_key: "orders", value_numeric: 3, currency: null }, { observed_on: "2026-12-29", metric_key: "ad_spend", value_numeric: 5, currency: null }],
};

let host: HTMLDivElement;
let root: Root;

const off = () => {
  server.me.mockResolvedValue({ role: "admin", account: "Alpha Outfitters", slug: "alpha", downloads: false });
  actions.accountAction.mockResolvedValue({ state: "ok", role: "admin", downloads: false });
};

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  for (const mock of [...Object.values(server), ...Object.values(actions)]) mock.mockReset();
  server.me.mockResolvedValue({ role: "admin", account: "Alpha Outfitters", slug: "alpha", downloads: true });
  actions.accountAction.mockResolvedValue({ state: "ok", role: "admin", downloads: true });
  server.kpis.mockResolvedValue(FIGURES);
  server.connections.mockResolvedValue({ connections: [] });
  server.runs.mockResolvedValue({ runs: [] });
  server.signing.mockResolvedValue({ requests: [SIGNED] });
  server.mailSchedule.mockResolvedValue({ available: true, mail_set: true, schedule: null, last_sent: null });
  actions.loadPlanAction.mockResolvedValue({ ok: true, plan: PLAN });
  actions.loadOrdersAction.mockResolvedValue({ ok: true, orders: [ORDER] });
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
const buttons = () => [...host.querySelectorAll("button")].map((b) => b.textContent ?? "");
const FILE = /CSV|Excel|Sheets|Download|Export report/;

describe("a key with downloads", () => {
  it("is offered the files", async () => {
    await mount(<Dashboard />);
    expect(buttons()).toEqual(expect.arrayContaining(["Download CSV", "Download platform CSV"]));
  });
});

describe("a key without downloads", () => {
  beforeEach(off);

  it("sees the dashboard's figures and no CSV to take", async () => {
    await mount(<Dashboard />);
    expect(host.textContent).toContain("Platform figures");
    expect(buttons().filter((name) => FILE.test(name))).toEqual([]);
  });

  it("reads the inventory and takes no file or workbook from it", async () => {
    await mount(<InventoryPanel />);
    expect(host.textContent).toContain("Borealis");
    expect(buttons().filter((name) => FILE.test(name))).toEqual([]);
    expect(host.textContent).toContain("Downloads are off for this key.");
  });

  it("is told so on the reports page instead of being offered an export", async () => {
    await mount(<ReportsPanel />);
    expect(buttons()).not.toContain("Export report");
    expect(host.textContent).toContain("Downloads are off for this key.");
  });

  it("is offered no deck of the monthly email and no form to send one somewhere", async () => {
    server.mailSchedule.mockResolvedValue({ available: true, mail_set: true, schedule: { email: "team@example.com", day_of_month: 3, enabled: true }, last_sent: "2026-11", stores: [], decks: [] });
    await mount(<ReportsPanel />);
    expect(host.textContent).toContain("Monthly email");
    expect(buttons().filter((name) => /deck|Save email|Send a test/.test(name))).toEqual([]);
  });

  it("is offered no document download and no certificate", async () => {
    await mount(<SigningPanel />);
    expect(buttons()).not.toContain("Download document");
    expect(buttons()).not.toContain("Download certificate");
  });
});
