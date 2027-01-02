// @vitest-environment jsdom
/** What a person met on an ordinary day: a deadline read on the wrong day, an ad plan with no ads, a store's figures nobody could delete any more. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AccessPanel } from "@/components/AccessPanel";
import { LocalTime, SigningDates } from "@/components/LocalTime";
import { AdsSection } from "@/components/operations/AdsSection";
import { DisputesSection } from "@/components/operations/DisputesSection";
import { ShipmentsSection } from "@/components/operations/ShipmentsSection";
import { moment } from "@/lib/messages";

const server = vi.hoisted(() => ({ me: vi.fn(), access: vi.fn(), removeStore: vi.fn(), ads: vi.fn(), disputes: vi.fn(), readDisputes: vi.fn(), shipments: vi.fn() }));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...server } };
});
vi.mock("next/link", () => ({ default: (props: React.AnchorHTMLAttributes<HTMLAnchorElement>) => <a {...props} /> }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;

beforeEach(() => {
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  for (const mock of Object.values(server)) mock.mockReset();
  server.me.mockResolvedValue({ role: "admin", account: "Alpha", slug: "alpha" });
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  document.getElementById("announcer")?.remove();
  vi.unstubAllGlobals();
});

const mount = async (node: React.ReactNode) => {
  await act(async () => root.render(node));
  await act(async () => undefined);
};
const press = async (name: string) => {
  const button = [...host.querySelectorAll("button")].find((b) => (b.getAttribute("aria-label") ?? b.textContent) === name)!;
  await act(async () => button.click());
};

describe("a signing deadline", () => {
  const at = "2026-10-04T08:00:00Z";

  it("leaves the server in UTC and is read on the reader's own clock, with its zone", async () => {
    expect(renderToStaticMarkup(<LocalTime iso={at} />)).toBe("2026-10-04 08:00 UTC");
    await mount(<LocalTime iso={at} />);
    expect(host.textContent).toBe(moment(at));
  });

  it("is said the same way in the list of requests", async () => {
    await mount(<SigningDates request={{ status: "pending", created_at: "2026-10-01T08:00:00Z", expires_at: at, signed_at: null, declined_at: null, withdrawn_at: null, decline_reason: null }} />);
    expect(host.textContent).toBe(`Sent ${moment("2026-10-01T08:00:00Z")}. Due ${moment(at)}.`);
  });
});

describe("an ad plan for an account with nothing in it", () => {
  it("says no ad had results, and draws no empty table", async () => {
    server.ads.mockResolvedValue({
      currency: "USD", daily: false, campaigns: [], policy: null, writes: [],
      plan: { id: "p1", since: "2026-12-19", until: "2027-01-01", currency: "USD", trigger: "manual", applied_at: null, withheld: null, stats: [], actions: [], notes: [], names: {} },
    });
    await mount(<AdsSection canRun canWrite />);
    expect(host.textContent).toContain("No ad in this account had results between 2026-12-19 and 2027-01-01.");
    expect(host.textContent).not.toContain("The plan changes nothing.");
    expect(host.querySelector('table[aria-label="Ads ranked"]')).toBeNull();
  });
});

describe("a store disconnected with its figures kept", () => {
  it("is still listed, and its figures can still be deleted", async () => {
    server.access.mockResolvedValue({
      keys: [], portal_url: null, can_connect_store: false, can_add_client: false, stores: [],
      disconnected: [{ id: "c1", platform: "shopify", account: "demo.myshopify.com", name: "Sample store" }],
    });
    server.removeStore.mockResolvedValue({ id: "c1", figures_kept: false });
    await mount(<AccessPanel />);
    expect(host.textContent).toContain("Disconnected, with figures kept");
    await press("Yes, delete them: the figures of demo.myshopify.com");
    expect(server.removeStore).toHaveBeenCalledWith("c1");
    expect(host.textContent).toContain("demo.myshopify.com is removed.");
  });
});

describe("deleting a disconnected store's saved figures", () => {
  it("is said as deleting them, not as disconnecting a store", async () => {
    server.access.mockResolvedValue({
      keys: [], portal_url: null, can_connect_store: false, can_add_client: false, stores: [],
      disconnected: [{ id: "c1", platform: "shopify", account: "demo.myshopify.com", name: "Sample store" }],
    });
    server.removeStore.mockImplementation(() => new Promise(() => undefined));
    await mount(<AccessPanel />);
    await press("Yes, delete them: the figures of demo.myshopify.com");
    expect(host.textContent).toContain("Deleting the saved figures");
    expect(host.textContent).not.toContain("Disconnecting the store");
  });
});

describe("shipments on a narrow screen", () => {
  it("name every cell, so that a row can be read stacked", async () => {
    server.shipments.mockResolvedValue({ older: 0, shipments: [{ order_id: "1005", tracking_number: "AB1", status: "needs_carrier", needs: "carrier", note: "Add its carrier code on this order.", task_id: null, task_status: null, told: null }] });
    await mount(<ShipmentsSection canRun />);
    expect(host.querySelector(".table-wrap.stack")).not.toBeNull();
    const cells = [...host.querySelectorAll("tbody tr > *")];
    expect(cells.map((c) => c.getAttribute("data-label"))).toEqual(["Order", "Tracking number", "Status", "Customer told", "Task", "Note", "Change"]);
    expect(cells.map((c) => c.getAttribute("role"))).toEqual(["rowheader", "cell", "cell", "cell", "cell", "cell", "cell"]);
  });
});

describe("copying a dispute fact while the disputes are being read", () => {
  it("copies at once, and does not wait for the read", async () => {
    const writeText = vi.fn(async () => undefined);
    vi.stubGlobal("navigator", { ...window.navigator, clipboard: { writeText } });
    server.disputes.mockResolvedValue({
      stores: [{ connection_id: "c1", store: "demo.myshopify.com", read_at: null, problem: null }], others: [], left: [], evidence: {}, stats: { total: 1, at_stake: {}, win_rate_pct: null },
      queue: [{ connection_id: "c1", store: "demo.myshopify.com", dispute_id: "d1", order_id: "9", order_name: "#1009", status: "needs_response", reason: "fraudulent", amount: 20, currency: "USD", evidence_due_by: "2027-02-01T00:00:00Z", bucket: "later", facts: { carrier: "UPS" }, typed: {}, hours_left: 700, contact_customer_first: false, missing: [], have: [] }],
    });
    server.readDisputes.mockReturnValue(new Promise(() => undefined));
    await mount(<DisputesSection canRun />);
    await press("Read disputes of demo.myshopify.com");
    const copy = [...host.querySelectorAll("button")].find((b) => b.getAttribute("aria-label")?.startsWith("Copy "))!;
    await act(async () => copy.click());
    expect(writeText).toHaveBeenCalledWith("UPS");
    expect(host.textContent).toContain("Copied: ");
  });
});
