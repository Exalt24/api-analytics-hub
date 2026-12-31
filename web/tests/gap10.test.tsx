// @vitest-environment jsdom
/** The gaps the tenth review round found on Publish, Operations, Signing, the Access page and the monthly email. The server is a stand-in. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AccessPanel } from "@/components/AccessPanel";
import { MonthlyEmail, nextSend } from "@/components/MonthlyEmail";
import { OperationsPanel } from "@/components/operations/OperationsPanel";
import { PublishPanel } from "@/components/PublishPanel";
import { SigningPanel } from "@/components/SigningPanel";
import { ApiError } from "@/lib/api";

const calls = vi.hoisted(() => ({
  me: vi.fn(), social: vi.fn(), queuePost: vi.fn(), signing: vi.fn(), access: vi.fn(), newClientKey: vi.fn(),
  mailSchedule: vi.fn(), testMail: vi.fn(), tools: vi.fn(), shipments: vi.fn(), addShipment: vi.fn(), receipts: vi.fn(), ads: vi.fn(), comments: vi.fn(), disputes: vi.fn(), platforms: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...calls } };
});
vi.mock("next/link", () => ({ default: (props: React.AnchorHTMLAttributes<HTMLAnchorElement>) => <a {...props} /> }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  for (const mock of Object.values(calls)) mock.mockReset();
  calls.me.mockResolvedValue({ role: "admin", account: "Alpha Outfitters", slug: "alpha", downloads: true });
  calls.tools.mockResolvedValue({ tools: [] });
  calls.shipments.mockResolvedValue({ shipments: [] });
  calls.receipts.mockResolvedValue({ receipts: [], skipped: [] });
  calls.ads.mockResolvedValue({ plan: null, daily: false, writes: [] });
  calls.comments.mockResolvedValue({ rules: {}, auto: false, done: [], queue: [] });
  calls.disputes.mockResolvedValue({ queue: [], others: [], stats: { total: 0, win_rate_pct: null, at_stake: {} }, evidence: {}, stores: [] });
  calls.platforms.mockResolvedValue({ platforms: [] });
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  document.getElementById("announcer")?.remove();
});

const settle = async () => act(async () => new Promise((done) => setTimeout(done, 90)));
const mount = async (node: React.ReactNode) => {
  await act(async () => root.render(node));
  await settle();
};
const nameOf = (el: Element) => el.getAttribute("aria-label") ?? el.textContent?.trim() ?? "";
const press = async (name: string | RegExp) => {
  const control = [...host.querySelectorAll<HTMLElement>("button, summary")].find((c) => (typeof name === "string" ? nameOf(c) === name : name.test(nameOf(c))));
  expect(control, String(name)).toBeDefined();
  await act(async () => control!.click());
  await settle();
};
const form = (label: string) => host.querySelector<HTMLFormElement>(`form[aria-label="${label}"]`) as HTMLFormElement;
const send = async (of: HTMLFormElement, values: Record<string, string> = {}) => {
  for (const [name, value] of Object.entries(values)) (of.querySelector(`[name="${name}"]`) as HTMLInputElement).value = value;
  await act(async () => of.requestSubmit());
  await settle();
};
const text = () => host.textContent ?? "";

describe("publish", () => {
  const post = { id: "p1", account_id: "gone", text: "Open late", title: "", image_url: "", link: "", publish_at: "2027-03-01T10:00:00+00:00", state: "failed", result: "", url: null, detail: "", network: "pinterest", account: "board" };

  it("picks no account for a post whose own account is gone, and sends nothing until one is chosen", async () => {
    calls.social.mockResolvedValue({ can_connect: true, networks: { bluesky: [] }, accounts: [{ id: "a1", network: "bluesky", account: "alpha.bsky.social", connected: true }], posts: [post], older: false });
    await mount(<PublishPanel />);
    await press(/^Correct and post again:/);
    const edited = [...host.querySelectorAll("form")].find((f) => f.textContent?.includes("The account this post was for is not connected")) as HTMLFormElement;
    expect(edited).toBeDefined();
    expect((edited.querySelector('[name="account"]') as HTMLSelectElement).value).toBe("");
    await send(edited);
    expect(calls.queuePost).not.toHaveBeenCalled();
    expect((edited.querySelector('[name="account"]') as HTMLSelectElement).getAttribute("aria-invalid")).toBe("true");
  });
});

describe("a shipment that failed", () => {
  it("is tried again in one press, with the number it has", async () => {
    calls.shipments.mockResolvedValue({ shipments: [{ order_id: "1001", tracking_number: "RR123", status: "failed", tracking_status: null, note: "17TRACK refused the key.", task_status: null, task_id: null, customer_told: false, told_number: null }] });
    calls.addShipment.mockResolvedValue({ status: "registered", order_id: "1001", note: "" });
    await mount(<OperationsPanel />);
    await press("Try again: order 1001");
    expect(calls.addShipment).toHaveBeenCalledWith({ order_id: "1001", tracking_number: "RR123", was: "RR123" });
  });
});

describe("a signing request that waits", () => {
  const request = { id: "r1", document_name: "Retainer.txt", signer_name: "Ana Reyes", signer_email: "ana@example.com", status: "pending", created_at: "2026-12-30T01:00:00Z", expires_at: "2027-01-02T01:00:00Z", client_link: null };

  it("says whether the client has opened it, and which key signed a signed one", async () => {
    calls.signing.mockResolvedValue({
      requests: [
        { ...request, opened_at: null },
        { ...request, id: "r2", opened_at: "2026-12-30T03:00:00Z" },
        { ...request, id: "r3", status: "signed", signed_at: "2026-12-30T04:00:00Z", opened_at: "2026-12-30T03:00:00Z", signed_with: "client Ana" },
      ],
    });
    await mount(<SigningPanel />);
    expect(text()).toContain("Not opened yet.");
    expect(text()).toContain("Opened ");
    expect(text()).toContain("Signed with the key client Ana.");
  });
});

describe("the access page", () => {
  const access = {
    portal_url: null, can_connect_store: true, can_add_client: true,
    keys: [
      { id: "k1", label: "owner", role: "admin", created_at: "2026-12-01T00:00:00Z", revoked_at: null, current: true, last_used_at: "2026-12-30T05:00:00Z" },
      { id: "k2", label: "Ana", role: "viewer", created_at: "2026-12-02T00:00:00Z", revoked_at: null, current: false, last_used_at: null },
    ],
  };

  it("says when each key was last used", async () => {
    calls.access.mockResolvedValue(access);
    await mount(<AccessPanel />);
    expect(text()).toContain("Last used ");
    expect(text()).toContain("Not used yet.");
  });

  it("makes a new admin key for a client whose first one was lost", async () => {
    calls.access.mockResolvedValue(access);
    calls.newClientKey.mockResolvedValue({ name: "Bravo", slug: "bravo", key: "aah_bravo_again", portal_url: null });
    await mount(<AccessPanel />);
    await send(form("Make a new admin key for a client"), { slug: "bravo" });
    expect(calls.newClientKey).not.toHaveBeenCalled();
    await send(form("Make a new admin key for a client"), { slug: "bravo", agency: "the-agency-key" });
    expect(calls.newClientKey).toHaveBeenCalledWith("bravo", "the-agency-key");
    expect(text()).toContain("A new admin key for Bravo.");
    expect(text()).toContain("aah_bravo_again");
  });
});

describe("the monthly email", () => {
  const state = { available: true, mail_set: true, schedule: { email: "owner@example.com", day_of_month: 3, enabled: true }, last_sent: "2026-11" };

  it("sends a test to the saved address and says why when it cannot", async () => {
    calls.mailSchedule.mockResolvedValue(state);
    calls.testMail.mockResolvedValueOnce({ sent_to: "owner@example.com" }).mockRejectedValue(new ApiError(429, "A test was sent less than a minute ago. Look for it, then try again."));
    await mount(<MonthlyEmail apiKey="aah_admin_key_1" writer />);
    await press("Send a test to owner@example.com");
    expect(text()).toContain("A test message is on its way to owner@example.com.");
    await press("Send a test to owner@example.com");
    expect(text()).toContain("less than a minute ago");
  });

  it("says when the next report goes and what it covers", () => {
    const now = new Date(2026, 11, 31);
    expect(nextSend(3, "2026-11", now)).toBe("Next: 3 January 2027, with the report for December 2026.");
    expect(nextSend(3, "2026-10", now)).toBe("Last month's report goes at the server's next daily run.");
    expect(nextSend(28, null, new Date(2026, 11, 5))).toBe("Next: 28 December 2026, with the report for November 2026.");
  });
});
