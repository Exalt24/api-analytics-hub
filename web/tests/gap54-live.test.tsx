// @vitest-environment jsdom
/** A choice in a drop-down stays what it was when the list under it changes: the browser would otherwise put the first entry in its place. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PublishPanel } from "@/components/PublishPanel";
import { TextingPanel } from "@/components/TextingPanel";
import { boxNote } from "@/lib/boxes";

const calls = vi.hoisted(() => ({ me: vi.fn(), social: vi.fn(), queuePost: vi.fn(), texting: vi.fn() }));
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
  vi.setSystemTime(new Date("2027-03-01T09:00:00Z"));
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  for (const mock of Object.values(calls)) mock.mockReset();
  calls.me.mockResolvedValue({ role: "admin", account: "Alpha Outfitters", slug: "alpha", downloads: true });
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
const text = () => host.textContent ?? "";
const bluesky = { id: "a1", network: "bluesky", account: "alpha.bsky.social", connected: true };
const pinterest = { id: "a2", network: "pinterest", account: "board", connected: true };
const post = (over: Record<string, unknown> = {}) => ({
  id: "p1", account_id: "a1", text: "Open late on Friday", title: "", image_url: "", link: "", publish_at: "2027-03-01T09:00:00+00:00",
  state: "queued", result: "", url: null, detail: "", network: "bluesky", account: "alpha.bsky.social", ...over,
});
// a post that is due keeps the page reading, so each step of the list arrives without anything being pressed
const social = (accounts: unknown[], posts: unknown[] = [post()]) => ({ can_connect: true, networks: { bluesky: [] }, accounts, posts, older: false });
const writing = () => host.querySelector<HTMLSelectElement>('form[aria-label="Write a post"] select[name="account"]') as HTMLSelectElement;
const submit = async (label: string) => {
  await act(async () => host.querySelector<HTMLFormElement>(`form[aria-label^="${label}"]`)?.requestSubmit());
  await pass();
};

describe("the account a post is for", () => {
  it("stays picked when it is disconnected, and is not posted to another", async () => {
    calls.social.mockResolvedValueOnce(social([bluesky, pinterest])).mockResolvedValue(social([bluesky]));
    await mount(<PublishPanel />);
    await act(async () => {
      writing().value = "a2";
      writing().dispatchEvent(new Event("change", { bubbles: true }));
    });
    await pass(3_100);
    expect(writing().value).toBe("a2");
    expect(writing().selectedOptions[0].textContent).toContain("(not connected)");
    await submit("Write a post");
    expect(calls.queuePost).not.toHaveBeenCalled();
    expect(text()).toContain("Choose a connected account before posting.");
  });

  it("is not filled in by itself when the one a failed post was for comes back", async () => {
    const failed = post({ id: "p9", account_id: "a2", state: "failed", network: "pinterest", account: "board", publish_at: "2027-02-01T09:00:00+00:00" });
    calls.social.mockResolvedValueOnce(social([bluesky], [post(), failed])).mockResolvedValue(social([bluesky, pinterest], [post(), failed]));
    await mount(<PublishPanel />);
    const again = () => host.querySelector<HTMLSelectElement>('form[aria-label^="Correct and post again"] select[name="account"]') as HTMLSelectElement;
    expect(again().value).toBe("");
    await pass(3_100);
    expect(again().value).toBe("");
    await submit("Correct and post again");
    expect(calls.queuePost).not.toHaveBeenCalled();
  });

  it("is left unpicked when a kept draft names one that is gone", async () => {
    calls.social.mockResolvedValue(social([bluesky, pinterest], []));
    await mount(<PublishPanel />);
    await act(async () => {
      writing().value = "a2";
      writing().dispatchEvent(new Event("change", { bubbles: true }));
    });
    act(() => root.unmount());
    root = createRoot(host);
    calls.social.mockResolvedValueOnce(social([bluesky])).mockResolvedValue(social([bluesky, { ...pinterest, id: "a3" }]));
    await mount(<PublishPanel />);
    expect(writing().selectedIndex).toBe(-1);
    await pass(3_100);
    expect(writing().value).toBe("");
  });
});

describe("the number a text is sent from", () => {
  it("stays picked when that number is unlinked while the form is open", async () => {
    const CAMPAIGN = { campaign_id: "visits", brand_id: "acme", use_case: "visits", marketing: false, status: "approved", opt_out_reply: "Stopped.", help_reply: "Call us." };
    const queued = { key: "k", from_number: "+15550000001", to_number: "+15550000009", body: "hi", state: "queued", segments: 1, parts_sent: 0, detail: "", created_at: "2027-03-01T08:59:00+00:00" };
    const texting = (numbers: string[]) => ({
      can_send: true, brands: [{ brand_id: "acme", type: "standard", status: "verified", tax_id: "12-3" }], campaigns: [CAMPAIGN], numbers: numbers.map((number) => ({ number, campaign_id: "visits" })),
      opt_ins: 1, opt_outs: 0, consents: [], messages: [queued], inbound: [], older_texts: false, older_replies: false,
    });
    calls.texting.mockResolvedValueOnce(texting(["+15550000001", "+15550000002"])).mockResolvedValue(texting(["+15550000001"]));
    await mount(<TextingPanel />);
    const from = () => host.querySelector<HTMLSelectElement>('select[name="from"]') as HTMLSelectElement;
    await act(async () => {
      from().value = "+15550000002";
      from().dispatchEvent(new Event("change", { bubbles: true }));
    });
    await pass(5_100);
    expect(from().value).toBe("+15550000002");
    expect(from().selectedOptions[0].textContent).toContain("(removed)");
  });
});

describe("a sign-in box that is needed with others", () => {
  it("says what it is needed with, and does not call itself optional", () => {
    expect(boxNote({ optional: true, secret: true, note: "this or a refresh token" })).toBe(" (this or a refresh token)");
    expect(boxNote({ optional: true, secret: false, note: null })).toBe(" (optional)");
    expect(boxNote({ secret: false }, true)).toBe(" (leave empty to keep it)");
  });
});
