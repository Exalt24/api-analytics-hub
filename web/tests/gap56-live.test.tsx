// @vitest-environment jsdom
/** A post that did not go out, and a post changed under an open page: neither is sent twice or cancelled unseen. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PublishPanel } from "@/components/PublishPanel";
import { connectionSlug } from "@/lib/report/download";

const calls = vi.hoisted(() => ({ me: vi.fn(), social: vi.fn(), queuePost: vi.fn(), cancelPost: vi.fn() }));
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
  window.scrollBy = vi.fn() as unknown as typeof window.scrollBy;
  Element.prototype.scrollIntoView = () => undefined;
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  document.getElementById("announcer")?.remove();
});

const wait = () => act(async () => new Promise((done) => setTimeout(done, 20)));
const base = { id: "p1", account_id: "a1", text: "Open late", title: "", image_url: "", link: "", publish_at: "2099-01-01T09:00:00+00:00", state: "queued", result: "", url: null, detail: "", network: "bluesky", account: "alpha.bsky.social", posted_again: false };
const show = async (...posts: object[]) => {
  calls.social.mockResolvedValue({ can_connect: true, networks: { bluesky: [] }, accounts: [{ id: "a1", network: "bluesky", account: "alpha.bsky.social", connected: true }], posts, older: false });
  await act(async () => root.render(<PublishPanel />));
  await wait();
};

describe("cancelling a post", () => {
  it("says what the screen showed, so one rewritten elsewhere is not cancelled unseen", async () => {
    calls.cancelPost.mockResolvedValue({ state: "cancelled" });
    await show(base);
    await act(async () => [...host.querySelectorAll("button")].find((b) => b.getAttribute("aria-label")?.startsWith("Yes, cancel it:"))?.click());
    await wait();
    expect(calls.cancelPost).toHaveBeenCalledWith("p1", { account_id: "a1", text: "Open late", title: "", image_url: "", link: "", publish_at: "2099-01-01T09:00:00+00:00" });
  });
});

describe("a post that did not go out", () => {
  const failed = { ...base, state: "failed", publish_at: "2020-01-01T09:00:00+00:00" };

  it("names itself when it is posted again", async () => {
    calls.queuePost.mockResolvedValue({ id: "p2", state: "queued" });
    await show(failed);
    await act(async () => host.querySelector<HTMLFormElement>('form[aria-label^="Correct and post again:"]')?.requestSubmit());
    await wait();
    expect(calls.queuePost).toHaveBeenCalledWith(expect.objectContaining({ replaces: "p1", text: "Open late" }));
  });

  it("stops asking once it has been posted again", async () => {
    await show({ ...failed, posted_again: true });
    expect(host.querySelector('form[aria-label^="Correct and post again:"]')).toBeNull();
    expect(host.textContent).toContain("Posted again as a newer post.");
  });

  it("says a repeat from an old screen did not make a second one", async () => {
    calls.queuePost.mockResolvedValue({ id: "p2", state: "failed", already: true });
    await show(failed);
    await act(async () => host.querySelector<HTMLFormElement>('form[aria-label^="Correct and post again:"]')?.requestSubmit());
    await wait();
    expect(host.textContent).toContain("That post was already posted again, and that try did not go out.");
  });
});

describe("a downloaded file's name", () => {
  it("says which store it holds, and nothing when it holds them all", () => {
    const stores = [
      { id: "c1", platform: "shopify", display_name: "Main Street", external_account: "main.myshopify.com" },
      { id: "c2", platform: "square", display_name: "Main Street", external_account: "sq" },
      { id: "c3", platform: "shopify", display_name: "東京", external_account: "tokyo.myshopify.com" },
    ];
    expect(connectionSlug(stores, null)).toBe("");
    expect(connectionSlug(stores, "c1")).toBe("shopify-main-street-");
    expect(connectionSlug(stores, "c2")).toBe("square-main-street-");
    expect(connectionSlug(stores, "c3")).toBe("shopify-tokyo-myshopify-com-");
    expect(connectionSlug(stores, "gone")).toBe("one-connection-");
  });
});
