// @vitest-environment jsdom
/** A send whose answer is lost: the same text pressed again keeps its key and is said to have gone already, a different text gets a key of its own. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { TextingPanel } from "@/components/TextingPanel";
import { ApiError } from "@/lib/api";

const server = vi.hoisted(() => ({ me: vi.fn(), texting: vi.fn(), sendText: vi.fn(), countSegments: vi.fn() }));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...server } };
});

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;
const LOST = new ApiError(0, "no answer");
const answer = (state: string, already = false) => ({ state, segments: 1, already });

beforeEach(async () => {
  window.localStorage.clear();
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  for (const mock of Object.values(server)) mock.mockReset();
  server.me.mockResolvedValue({ role: "operator", account: "Alpha Outfitters", slug: "alpha" });
  server.texting.mockResolvedValue({ can_send: true, brands: [], campaigns: [], numbers: [{ number: "+15550000001", campaign_id: "visits" }], opt_ins: 1, opt_outs: 0, messages: [], inbound: [] });
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  await act(async () => root.render(<TextingPanel />));
  await act(async () => undefined);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
});

const box = (name: string) => host.querySelector<HTMLInputElement>(`[name="${name}"]`) as HTMLInputElement;
async function send(to: string, text: string) {
  box("to").value = to;
  box("text").value = text;
  await act(async () => [...host.querySelectorAll("button")].find((b) => b.textContent === "Send")?.click());
  await act(async () => undefined);
}
const keys = () => server.sendText.mock.calls.map((call) => (call[0] as { key: string }).key);

describe("a text whose answer was lost", () => {
  it("keeps its key when pressed again, and is said to have gone already", async () => {
    server.sendText.mockRejectedValueOnce(LOST).mockResolvedValue(answer("delivered", true));
    await send("+15551234567", "See you at ten.");
    await send("+15551234567", "See you at ten.");
    expect(keys()[1]).toBe(keys()[0]);
    expect(host.textContent).toContain("That text already went out, so it was not sent again.");
    expect(host.textContent).not.toContain("Queued as");
  });

  it("does not swallow a different text: that one gets its own key", async () => {
    server.sendText.mockRejectedValueOnce(LOST).mockRejectedValueOnce(LOST).mockResolvedValue(answer("queued"));
    await send("+15551234567", "See you at ten.");
    await send("+15551234567", "See you at eleven.");
    await send("+15557654321", "See you at eleven.");
    expect(new Set(keys()).size).toBe(3);
    expect(host.textContent).toContain("Queued as 1 segment.");
  });

  it("is still waiting, or was not delivered, and each is said as it is", async () => {
    server.sendText.mockRejectedValueOnce(LOST).mockResolvedValueOnce(answer("queued", true)).mockRejectedValueOnce(LOST).mockResolvedValue(answer("undelivered", true));
    await send("+15551234567", "One");
    await send("+15551234567", "One");
    expect(host.textContent).toContain("That text is already queued, so it was not queued twice.");
    await send("+15551234567", "Two");
    await send("+15551234567", "Two");
    expect(host.textContent).toContain("That text was taken before and is marked not delivered. Press Send to try it anew.");
    expect(box("text").value).toBe("Two");
    await send("+15551234567", "Two");
    expect(keys()[4]).not.toBe(keys()[3]);
  });
});
