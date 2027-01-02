// @vitest-environment jsdom
/** The gaps the tenth review round found on Publish, Operations, Signing, the Access page and the monthly email. The server is a stand-in. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import Dashboard from "@/app/page";
import { AccessPanel } from "@/components/AccessPanel";
import { FocusKeeper } from "@/components/FocusKeeper";
import { SiteNav } from "@/components/SiteNav";
import { MonthlyEmail, nextSend } from "@/components/MonthlyEmail";
import { OperationsPanel } from "@/components/operations/OperationsPanel";
import { PublishPanel } from "@/components/PublishPanel";
import { SigningPanel } from "@/components/SigningPanel";
import { ApiError } from "@/lib/api";
import { refusalPage } from "@/lib/portal";

const calls = vi.hoisted(() => ({
  kpis: vi.fn(), connections: vi.fn(), runs: vi.fn(), me: vi.fn(), social: vi.fn(), queuePost: vi.fn(), signing: vi.fn(), access: vi.fn(), newClientKey: vi.fn(),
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

describe("a cancelled post brought back", () => {
  const post = { id: "p3", account_id: "a1", text: "Open late", title: "", image_url: "", link: "", publish_at: "2099-03-01T10:00:00+00:00", state: "cancelled", result: "", url: null, detail: "", network: "bluesky", account: "alpha.bsky.social" };
  const social = (p: object) => ({ can_connect: true, networks: { bluesky: [] }, accounts: [{ id: "a1", network: "bluesky", account: "alpha.bsky.social", connected: true }], posts: [p], older: false });
  const again = async () => {
    await mount(<PublishPanel />);
    await press(/^Post again:/);
    return host.querySelector<HTMLFormElement>('form[aria-label^="Post again:"]') as HTMLFormElement;
  };

  it("keeps a time that is still ahead, so that it does not go out at once", async () => {
    calls.social.mockResolvedValue(social(post));
    calls.queuePost.mockResolvedValue({ id: "p4", state: "queued" });
    await send(await again());
    expect(calls.queuePost).toHaveBeenCalledWith(expect.objectContaining({ publish_at: expect.stringMatching(/^2099-0(2-28|3-0[12])T/) }));
  });

  it("leaves the box empty for a time that has gone by", async () => {
    calls.social.mockResolvedValue(social({ ...post, publish_at: "2026-01-05T10:00:00+00:00" }));
    const box = (await again()).querySelector<HTMLInputElement>('[name="at"]') as HTMLInputElement;
    expect(box.value).toBe("");
  });
});

describe("a post that may or may not be up", () => {
  const post = { id: "p2", account_id: "a1", text: "Open late", title: "", image_url: "", link: "", publish_at: "2026-12-30T10:00:00+00:00", state: "unknown", result: "", url: null, detail: "", network: "bluesky", account: "alpha.bsky.social" };

  it("can be posted again with its words once someone has looked", async () => {
    calls.social.mockResolvedValue({ can_connect: true, networks: { bluesky: [] }, accounts: [{ id: "a1", network: "bluesky", account: "alpha.bsky.social", connected: true }], posts: [post], older: false });
    calls.queuePost.mockResolvedValue({ id: "p3", state: "queued" });
    await mount(<PublishPanel />);
    await press(/^Post again if it is missing:/);
    const again = host.querySelector<HTMLFormElement>('form[aria-label^="Post again if it is missing:"]') as HTMLFormElement;
    await send(again);
    expect(calls.queuePost).toHaveBeenCalledWith(expect.objectContaining({ account_id: "a1", text: "Open late" }));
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
    await send(form("Make a new admin key for a client"), { lost_slug: "bravo" });
    expect(calls.newClientKey).not.toHaveBeenCalled();
    await send(form("Make a new admin key for a client"), { lost_slug: "bravo", lost_agency: "the-agency-key" });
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

describe("on the keyboard", () => {
  it("says on a server without mail that nothing goes out, and says a repeated refusal again", async () => {
    calls.mailSchedule.mockResolvedValue({ available: true, mail_set: false, schedule: null, last_sent: null });
    await mount(<MonthlyEmail apiKey="aah_admin_key_1" writer />);
    await send(host.querySelector("form") as HTMLFormElement, { email: "nobody" });
    const first = host.querySelector("#email-refused");
    await send(host.querySelector("form") as HTMLFormElement, { email: "nobody" });
    expect(host.querySelector("#email-refused")?.textContent).toBe("Type one email address.");
    expect(host.querySelector("#email-refused")).not.toBe(first);
  });

  it("does not tell a viewer a report was sent by a server that cannot send", async () => {
    calls.mailSchedule.mockResolvedValue({ available: true, mail_set: false, schedule: { email: "client@example.com", day_of_month: 1, enabled: true }, last_sent: null });
    await mount(<MonthlyEmail apiKey="aah_viewer_key_1" writer={false} />);
    expect(text()).toContain("Set to go to client@example.com.");
    expect(text()).not.toContain("Sent to client@example.com.");
  });

  it("says what became of a post that was waiting", async () => {
    const post = { id: "p9", account_id: "a1", text: "Open late", title: "", image_url: "", link: "", publish_at: "2026-01-01T00:00:00+00:00", state: "sending", result: "", url: null, detail: "", network: "bluesky", account: "alpha.bsky.social" };
    const social = { can_connect: true, networks: { bluesky: [] }, accounts: [{ id: "a1", network: "bluesky", account: "alpha.bsky.social", connected: true }], older: false };
    calls.social.mockResolvedValueOnce({ ...social, posts: [post] }).mockResolvedValue({ ...social, posts: [{ ...post, state: "failed", detail: "The network refused it." }] });
    await mount(<PublishPanel />);
    await act(async () => new Promise((done) => setTimeout(done, 3300)));
    expect(document.getElementById("announcer")?.textContent).toContain('The post "Open late" failed: The network refused it.');
  }, 10_000);

  it("leaves the keyboard on the row whose number was saved", async () => {
    const row = { order_id: "1002", tracking_number: "OLD1", status: "registered", tracking_status: null, note: "", task_status: null, task_id: null, customer_told: false, told_number: null };
    calls.shipments.mockResolvedValueOnce({ shipments: [row] }).mockResolvedValue({ shipments: [{ ...row, tracking_number: "NEW2" }] });
    calls.addShipment.mockResolvedValue({ status: "registered", order_id: "1002", note: "" });
    await mount(
      <>
        <FocusKeeper />
        <OperationsPanel />
      </>,
    );
    const edit = form("Edit order 1002");
    (edit.querySelector('[name="tracking_number"]') as HTMLInputElement).value = "NEW2";
    await act(async () => {
      edit.querySelector<HTMLElement>('[name="tracking_number"]')!.focus();
      edit.requestSubmit();
    });
    await settle();
    await settle();
    expect([document.activeElement?.tagName, document.activeElement?.textContent]).toEqual(["TH", "1002"]);
  });

  it("keeps Try again on the dashboard while it asks again", async () => {
    calls.kpis.mockRejectedValue(new ApiError(500, "down"));
    calls.connections.mockRejectedValue(new ApiError(500, "down"));
    calls.runs.mockRejectedValue(new ApiError(500, "down"));
    await mount(<Dashboard />);
    const button = [...host.querySelectorAll("button")].find((b) => b.textContent === "Try again" && !b.getAttribute("aria-label"))!;
    let release: (v: unknown) => void = () => undefined;
    calls.kpis.mockImplementation(() => new Promise((_, refuse) => (release = refuse)));
    await act(async () => button.click());
    expect(button.isConnected).toBe(true);
    await act(async () => release(new ApiError(500, "down")));
    await settle();
    expect(button.isConnected).toBe(true);
  });

  it("has one set of page links in one order, and marks the page being read", async () => {
    await mount(<SiteNav here="/publish" />);
    const links = [...host.querySelectorAll("a")].map((a) => a.textContent);
    expect(links).toEqual(["Reports", "Inventory", "Signing", "Texting", "Publish", "Operations", "Access", "Back to the dashboard"]);
    expect(host.querySelector('[aria-current="page"]')?.textContent).toBe("Publish");
  });

  it("offers one way on from a report page opened signed out", async () => {
    const out = await refusalPage(401, "Sign in with your viewer key first.", "/").text();
    expect(out.match(/<a /g)).toHaveLength(1);
    expect(out).toContain('<a href="/">Sign in</a>');
    expect((await refusalPage(503, "Not now.", "/report?month=2026-12").text()).match(/<a /g)).toHaveLength(2);
  });
});

