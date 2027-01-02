// @vitest-environment jsdom
/** What the fifty third round met while using the app: a post going out while the page is open, figures after a sync, a store that moved. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PlatformSection } from "@/components/PlatformSection";
import { PublishPanel } from "@/components/PublishPanel";
import { SearchPanel } from "@/components/SearchPanel";
import { ApiError } from "@/lib/api";

const calls = vi.hoisted(() => ({ me: vi.fn(), social: vi.fn(), changePost: vi.fn(), searchQueries: vi.fn(), platforms: vi.fn(), replaceCredentials: vi.fn() }));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...calls } };
});
vi.mock("next/link", () => ({ default: (props: React.AnchorHTMLAttributes<HTMLAnchorElement>) => <a {...props} /> }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;
const START = new Date("2027-03-01T09:00:00Z");

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(START);
  window.localStorage.clear();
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
// minute by minute: effects that a timer leads to run between the steps, as they would in a browser
const minutes = async (n: number) => {
  for (let i = 0; i < n; i++) await pass(60_000);
};
const mount = async (node: React.ReactNode) => {
  await act(async () => root.render(node));
  await pass();
};
const text = () => host.textContent ?? "";
const post = (over: Record<string, unknown> = {}) => ({
  id: "p1", account_id: "a1", text: "Open late on Friday", title: "", image_url: "", link: "", publish_at: "2027-03-01T09:05:00+00:00",
  state: "queued", result: "", url: null, detail: "", network: "bluesky", account: "alpha.bsky.social", ...over,
});
const social = (posts: unknown[]) => ({ can_connect: true, networks: { bluesky: [] }, accounts: [{ id: "a1", network: "bluesky", account: "alpha.bsky.social", connected: true }], posts, older: false });
const words = () => host.querySelector<HTMLTextAreaElement>('form[aria-label^="Edit:"] textarea[name="text"]') as HTMLTextAreaElement;

describe("a post due some minutes from now", () => {
  it("is read again around its time without anything being pressed", async () => {
    calls.social.mockResolvedValue(social([post()]));
    await mount(<PublishPanel />);
    await minutes(3);
    expect(calls.social).toHaveBeenCalledTimes(1);
    calls.social.mockResolvedValue(social([post({ state: "published" })]));
    await minutes(3);
    expect(calls.social.mock.calls.length).toBeGreaterThan(1);
    expect(text()).toContain("Earlier posts");
    expect(text()).not.toContain("Waiting to go out");
    expect(text()).not.toContain("your change was not saved");
  });

  it("hands back what was typed into it when it goes out before being saved", async () => {
    calls.social.mockResolvedValue(social([post()]));
    await mount(<PublishPanel />);
    words().value = "Open late on Saturday";
    calls.social.mockResolvedValue(social([post({ state: "published" })]));
    await minutes(6);
    expect(text()).toContain("your change was not saved");
    expect(text()).toContain("Open late on Saturday");
    await act(async () => [...host.querySelectorAll("button")].find((b) => b.textContent === "Dismiss")?.click());
    expect(text()).not.toContain("Open late on Saturday");
  });

  it("hands it back when the save itself is refused because it has gone", async () => {
    calls.social.mockResolvedValueOnce(social([post()])).mockResolvedValue(social([post({ state: "published" })]));
    calls.changePost.mockRejectedValue(new ApiError(409, "Only a post that is still waiting can be changed."));
    await mount(<PublishPanel />);
    words().value = "Open late on Saturday";
    await act(async () => host.querySelector<HTMLFormElement>('form[aria-label^="Edit:"]')?.requestSubmit());
    await pass();
    expect(text()).toContain("your change was not saved");
    expect(text()).toContain("Open late on Saturday");
  });
});

describe("the search queries", () => {
  it("are read again when a sync has ended", async () => {
    const row = (clicks: number) => ({ query: "wool cap", clicks, impressions: 10, position: 2 });
    calls.searchQueries.mockResolvedValueOnce({ days: 28, top: [], like: null }).mockResolvedValue({ days: 28, top: [row(63)], like: null });
    await mount(<SearchPanel synced={0} />);
    expect(text()).not.toContain("wool cap");
    await mount(<SearchPanel synced={1} />);
    expect(text()).toContain("wool cap");
  });
});

describe("a store at a new address", () => {
  const odoo = { platform: "odoo", label: "Odoo", metrics: [], steps: [], link: null, movable: true, fields: [{ key: "base_url", label: "Server address", secret: false, hint: "", optional: false }] };
  const connection = { id: "c1", platform: "odoo", account: "https://old.odoo.com/books", name: null, notice: null };

  it("can be said to be the same one", async () => {
    calls.platforms.mockResolvedValue({ platforms: [odoo] });
    calls.replaceCredentials.mockResolvedValue({ id: "c1", notice: null });
    await mount(<PlatformSection connections={[connection]} canKeep onChanged={async () => true} />);
    const form = host.querySelector<HTMLFormElement>("details form") as HTMLFormElement;
    const box = form.querySelector<HTMLInputElement>('input[name="same_store"]') as HTMLInputElement;
    expect(box.closest("label")?.textContent).toContain("same store at a new address");
    (form.querySelector('[name="field-base_url"]') as HTMLInputElement).value = "https://new.odoo.com";
    box.checked = true;
    await act(async () => form.requestSubmit());
    await pass();
    expect(calls.replaceCredentials).toHaveBeenCalledWith("c1", { base_url: "https://new.odoo.com" }, true);
    expect(text()).toContain("counted twice");
  });
});