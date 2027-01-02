// @vitest-environment jsdom
/** Review round 61: an open Texting page looks for new replies once every sent text is final, and says one that arrives. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { TextingPanel } from "@/components/TextingPanel";

const server = vi.hoisted(() => ({ me: vi.fn(), texting: vi.fn() }));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...server } };
});
const said = vi.hoisted(() => [] as string[]);
vi.mock("@/lib/announce", async (original) => {
  const real = await original<typeof import("@/lib/announce")>();
  return { ...real, announce: (words: string) => void said.push(words) };
});

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;
const reply = (body: string, at: string) => ({ from_number: "+15551234567", to_number: "+15550000001", body, received_at: at });
const read = (...inbound: ReturnType<typeof reply>[]) => ({ can_send: true, brands: [], campaigns: [], numbers: [], opt_ins: 1, opt_outs: 0, messages: [], inbound });
let shown: "visible" | "hidden" = "visible";

beforeEach(async () => {
  vi.useFakeTimers();
  said.length = 0;
  shown = "visible";
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => shown });
  window.localStorage.clear();
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  for (const mock of Object.values(server)) mock.mockReset();
  server.me.mockResolvedValue({ role: "operator", account: "Alpha Outfitters", slug: "alpha" });
  server.texting.mockResolvedValue(read(reply("Thanks", "2027-01-02T08:00:00Z")));
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  await act(async () => root.render(<TextingPanel />));
  await act(async () => undefined);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.useRealTimers();
});

const wait = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));
const back = (as: "visible" | "hidden") =>
  act(async () => {
    shown = as;
    document.dispatchEvent(new Event("visibilitychange"));
  });

describe("an open Texting page with every text final", () => {
  it("looks for replies again before long, shows one that came and says it", async () => {
    server.texting.mockResolvedValue(read(reply("Wrong item, call me", "2027-01-02T08:05:00Z"), reply("Thanks", "2027-01-02T08:00:00Z")));
    expect(host.textContent).not.toContain("Wrong item");
    await wait(31_000);
    expect(host.textContent).toContain("Wrong item, call me");
    const replies = () => said.filter((words) => words.includes("repl"));
    expect(replies()).toEqual(["A new reply from +15551234567."]);
    await wait(30_000);
    expect(replies()).toHaveLength(1);
  });

  it("reads at once when the tab is come back to, and not while it is hidden", async () => {
    const before = server.texting.mock.calls.length;
    await back("hidden");
    await wait(90_000);
    expect(server.texting.mock.calls.length).toBe(before);
    await back("visible");
    expect(server.texting.mock.calls.length).toBe(before + 1);
  });
});
