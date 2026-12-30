// @vitest-environment jsdom
/** Texting and Publish: a first load that failed offers Try again, and the banner of a failed read goes once a later read works. */
import { act, type ReactElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PublishPanel } from "@/components/PublishPanel";
import { TextingPanel } from "@/components/TextingPanel";
import { ApiError } from "@/lib/api";

const server = vi.hoisted(() => ({ me: vi.fn(), texting: vi.fn(), social: vi.fn() }));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...server } };
});

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;
const DOWN = new ApiError(503, "The server is restarting.");

// a message still on its way, and a post due now, are what make each page read again on a timer
const texting = { can_send: true, brands: [], campaigns: [], numbers: [], opt_ins: 0, opt_outs: 0, inbound: [], messages: [{ key: "k1", number: "+15551234567", text: "hi", state: "queued", detail: "", segments: 1, at: "2026-01-01T00:00:00Z" }] };
const social = { can_connect: true, networks: { bluesky: [] }, accounts: [], posts: [{ id: "p1", network: "bluesky", account: "shop", state: "queued", detail: "", text: "hello", title: "", publish_at: "2026-01-01T00:00:00Z", result: "" }] };

beforeEach(() => {
  vi.useFakeTimers();
  window.localStorage.clear();
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  for (const mock of Object.values(server)) mock.mockReset();
  server.me.mockResolvedValue({ role: "admin", account: "Alpha Outfitters", slug: "alpha" });
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.useRealTimers();
});

async function open(panel: ReactElement) {
  await act(async () => root.render(panel));
  await act(async () => undefined);
}
const banner = () => [...host.querySelectorAll('[role="alert"]')].map((e) => e.textContent).join(" ");
const button = (name: string) => [...host.querySelectorAll("button")].find((b) => b.textContent === name);
const wait = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));

describe.each([
  { name: "texting", read: server.texting, answer: texting, panel: <TextingPanel />, every: 5000, heading: "Send a text" },
  { name: "publish", read: server.social, answer: social, panel: <PublishPanel />, every: 3000, heading: "Write a post" },
])("the $name page", ({ read, answer, panel, every, heading }) => {
  it("offers Try again when the first load fails, and shows the page once it works", async () => {
    read.mockRejectedValueOnce(DOWN).mockResolvedValue(answer);
    await open(panel);
    expect(banner()).toContain("error 503");
    expect(host.textContent).not.toContain("Loading");
    await act(async () => button("Try again")?.click());
    await act(async () => undefined);
    expect(host.textContent).toContain(heading);
    expect(banner()).toBe("");
    expect(button("Try again")).toBeUndefined();
  });

  it("drops the banner once a later read succeeds", async () => {
    read.mockResolvedValueOnce(answer).mockRejectedValueOnce(DOWN).mockResolvedValue(answer);
    await open(panel);
    await wait(every);
    expect(banner()).toContain("error 503");
    await wait(every);
    expect(banner()).toBe("");
  });
});
