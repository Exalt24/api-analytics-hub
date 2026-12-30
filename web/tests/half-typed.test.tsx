// @vitest-environment jsdom
/**
 * A date or time typed only in part reads as empty to the page, so a post went out at once and a key was made with no end. The servers are stand-ins;
 * jsdom never reports a half typed box, so the box is told to say it is one.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AccessPanel } from "@/components/AccessPanel";
import { PublishPanel } from "@/components/PublishPanel";

const server = vi.hoisted(() => ({ me: vi.fn(), access: vi.fn(), createKey: vi.fn(), social: vi.fn(), queuePost: vi.fn() }));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...server } };
});

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const SENTENCE = "Finish the date and time, or clear it.";
let host: HTMLDivElement;
let root: Root;

beforeEach(() => {
  window.localStorage.clear();
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  for (const mock of Object.values(server)) mock.mockReset();
  server.me.mockResolvedValue({ role: "admin", account: "Alpha Outfitters", slug: "alpha" });
  server.access.mockResolvedValue({ portal_url: null, can_connect_store: false, can_add_client: false, keys: [], stores: [] });
  server.social.mockResolvedValue({ accounts: [{ id: "a1", network: "bluesky", account: "alpha.bsky.social" }], posts: [], networks: {}, can_connect: false });
  server.createKey.mockResolvedValue({ label: "Ana", key: "aah_new", role: "viewer" });
  server.queuePost.mockResolvedValue({ id: "p1" });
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
};
const field = (name: string) => host.querySelector<HTMLInputElement>(`[name="${name}"]`) as HTMLInputElement;
const half = (name: string, badInput: boolean) => Object.defineProperty(field(name), "validity", { configurable: true, get: () => ({ badInput }) });
const press = async (name: string) => {
  const button = [...host.querySelectorAll("button")].find((b) => b.textContent === name);
  expect(button, name).toBeDefined();
  await act(async () => button?.click());
  await act(async () => undefined);
};
const beside = (name: string) => document.getElementById(field(name).getAttribute("aria-describedby") ?? "none")?.textContent;

describe("a half typed time on a post", () => {
  it("is refused beside its box, and nothing is queued until it is finished or cleared", async () => {
    await mount(<PublishPanel />);
    half("at", true);
    await press("Post");
    expect(server.queuePost).not.toHaveBeenCalled();
    expect(beside("at")).toBe(SENTENCE);
    expect(field("at").getAttribute("aria-invalid")).toBe("true");
    expect(document.activeElement).toBe(field("at"));
    half("at", false);
    await press("Post");
    expect(server.queuePost).toHaveBeenCalledTimes(1);
    expect(host.textContent).not.toContain(SENTENCE);
  });
});

describe("a half typed last day on a key", () => {
  it("is refused beside its box, and no key without an end is made", async () => {
    await mount(<AccessPanel />);
    field("label").value = "Ana";
    half("stops_on", true);
    await press("Make key");
    expect(server.createKey).not.toHaveBeenCalled();
    expect(beside("stops_on")).toBe(SENTENCE);
    expect(document.activeElement).toBe(field("stops_on"));
    half("stops_on", false);
    await press("Make key");
    expect(server.createKey).toHaveBeenCalledTimes(1);
  });
});
