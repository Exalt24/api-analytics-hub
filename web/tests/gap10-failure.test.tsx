// @vitest-environment jsdom
/** The faults the tenth round found when the connection drops or the mail and the server are down. The server is a stand-in. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AccessPanel } from "@/components/AccessPanel";
import { OperationsPanel } from "@/components/operations/OperationsPanel";
import { PublishPanel } from "@/components/PublishPanel";
import { SigningPanel } from "@/components/SigningPanel";
import { POLL_MS, SyncButton, UNHEARD_LIMIT } from "@/components/SyncButton";
import { RECHECK_MS } from "@/lib/account";
import { ApiError } from "@/lib/api";

const calls = vi.hoisted(() => ({
  me: vi.fn(), social: vi.fn(), queuePost: vi.fn(), signing: vi.fn(), createSigning: vi.fn(), access: vi.fn(), newClientKey: vi.fn(), syncNow: vi.fn(), runs: vi.fn(),
  tools: vi.fn(), shipments: vi.fn(), receipts: vi.fn(), ads: vi.fn(), comments: vi.fn(), disputes: vi.fn(), platforms: vi.fn(),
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
  vi.useFakeTimers();
  window.localStorage.clear();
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
  vi.useRealTimers();
});

const pass = async (ms = 100) => act(async () => vi.advanceTimersByTimeAsync(ms));
const mount = async (node: React.ReactNode) => {
  await act(async () => root.render(node));
  await pass();
};
const form = (label: string) => host.querySelector<HTMLFormElement>(`form[aria-label="${label}"]`) as HTMLFormElement;
const send = async (of: HTMLFormElement, values: Record<string, string> = {}) => {
  for (const [name, value] of Object.entries(values)) (of.querySelector(`[name="${name}"]`) as HTMLInputElement).value = value;
  await act(async () => of.requestSubmit());
  await pass();
};
const button = (name: string) => [...host.querySelectorAll("button")].find((b) => b.textContent === name);
const text = () => host.textContent ?? "";

const account = { id: "a1", network: "bluesky", account: "alpha.bsky.social", connected: true };
const social = { can_connect: true, networks: { bluesky: [] }, accounts: [account], posts: [], older: false };

describe("a post whose answer was lost", () => {
  it("is pressed again under the same key, and the lists can be read again meanwhile", async () => {
    calls.social.mockResolvedValueOnce(social).mockRejectedValue(new TypeError("Failed to fetch"));
    calls.queuePost.mockRejectedValueOnce(new TypeError("Failed to fetch")).mockResolvedValueOnce({ id: "p1", already: true });
    await mount(<PublishPanel />);
    await send(form("Write a post"), { text: "Open late" });
    expect(button("Try again")).toBeDefined();
    await send(form("Write a post"));
    const [first, second] = calls.queuePost.mock.calls.map(([body]) => body.key);
    expect(first).toMatch(/^web-/);
    expect(second).toBe(first);
    expect(text()).toContain("so it was not queued twice");
  });

  it("gets a key of its own when the words are changed", async () => {
    calls.social.mockResolvedValue(social);
    calls.queuePost.mockRejectedValue(new TypeError("Failed to fetch"));
    await mount(<PublishPanel />);
    await send(form("Write a post"), { text: "Open late" });
    await send(form("Write a post"), { text: "Open early" });
    const [first, second] = calls.queuePost.mock.calls.map(([body]) => body.key);
    expect(second).not.toBe(first);
  });
});

describe("a post that may already be out", () => {
  it("keeps the words and leaves the next press to the person", async () => {
    calls.social.mockResolvedValue(social);
    calls.queuePost.mockResolvedValueOnce({ id: "p1", already: true, state: "unknown" }).mockResolvedValueOnce({ id: "p2" });
    await mount(<PublishPanel />);
    await send(form("Write a post"), { text: "Open late" });
    expect(text()).toContain("may already be on");
    expect((form("Write a post").querySelector('[name="text"]') as HTMLTextAreaElement).value).toBe("Open late");
    await send(form("Write a post"));
    const [first, second] = calls.queuePost.mock.calls.map(([body]) => body.key);
    expect(second).not.toBe(first);
  });
});

describe("a signing request whose answer was lost", () => {
  it("is sent again under the same key, and says so", async () => {
    calls.signing.mockResolvedValueOnce({ requests: [] }).mockRejectedValue(new TypeError("Failed to fetch"));
    calls.createSigning.mockRejectedValue(new TypeError("Failed to fetch"));
    await mount(<SigningPanel />);
    const file = new File(["text"], "Agreement.pdf");
    Object.defineProperty(file, "arrayBuffer", { value: async () => new TextEncoder().encode("text").buffer });
    Object.defineProperty(host.querySelector('input[name="file"]') as HTMLInputElement, "files", { value: [file], configurable: true });
    const of = (host.querySelector('input[name="file"]') as HTMLInputElement).form as HTMLFormElement;
    await send(of, { name: "Ana Cruz", email: "ana@example.com" });
    await send(of);
    const [first, second] = calls.createSigning.mock.calls.map(([body]) => body.key);
    expect(first).toMatch(/^web-/);
    expect(second).toBe(first);
    expect(text()).toContain("will not make it twice");
  });
});

describe("a file with a very long name", () => {
  it("is sent with its end kept whole, never starting on half a character", async () => {
    calls.signing.mockResolvedValue({ requests: [] });
    calls.createSigning.mockRejectedValue(new TypeError("Failed to fetch"));
    await mount(<SigningPanel />);
    const end = "a".repeat(195) + ".pdf";
    const file = new File(["text"], "old \u{1F600}" + end);
    Object.defineProperty(file, "arrayBuffer", { value: async () => new TextEncoder().encode("text").buffer });
    Object.defineProperty(host.querySelector('input[name="file"]') as HTMLInputElement, "files", { value: [file], configurable: true });
    await send((host.querySelector('input[name="file"]') as HTMLInputElement).form as HTMLFormElement, { name: "Ana Cruz", email: "ana@example.com" });
    expect(calls.createSigning.mock.calls[0][0].document_name).toBe(end);
  });
});

describe("the form for a lost client key", () => {
  it("says what is wrong on itself and marks no box of the form above", async () => {
    calls.access.mockResolvedValue({ keys: [], stores: [], can_connect_store: true, can_add_client: true, connections: null, portal_url: null, signups: null });
    await mount(<AccessPanel />);
    const lost = form("Make a new admin key for a client");
    await send(lost);
    expect(lost.textContent).toContain("Type the client's short name.");
    expect(lost.querySelector('[name="lost_slug"]')?.getAttribute("aria-invalid")).toBe("true");
    expect(host.querySelector('[name="slug"]')?.getAttribute("aria-invalid")).toBeNull();
  });
});

describe("a page opened while the server was away", () => {
  it("asks about the key again and takes the write controls from a viewer", async () => {
    calls.me.mockRejectedValueOnce(new ApiError(0, "no answer")).mockResolvedValue({ role: "viewer", account: "Alpha Outfitters", slug: "alpha" });
    await mount(<OperationsPanel />);
    expect(text()).toContain("could not be checked yet");
    await pass(RECHECK_MS);
    expect(calls.me).toHaveBeenCalledTimes(2);
    expect(text()).not.toContain("could not be checked yet");
    expect(button("Follow order")).toBeUndefined();
  });
});

describe("a sync the server stopped answering about", () => {
  it("says it does not know how it went, and keeps the figures on the screen", async () => {
    const finished = vi.fn();
    calls.syncNow.mockResolvedValue({ accepted: true, queued_at: "2026-12-30T10:00:00+00:00" });
    calls.runs.mockRejectedValue(new TypeError("Failed to fetch"));
    await mount(<SyncButton targets={[{ id: "c1", name: "north.example" }]} days={30} onFinished={finished} />);
    await act(async () => (host.querySelector("button") as HTMLButtonElement).click());
    for (let look = 0; look < UNHEARD_LIMIT; look += 1) await pass(POLL_MS);
    expect(text()).toContain("how the sync went is not known");
    expect(finished).not.toHaveBeenCalled();
  });
});
