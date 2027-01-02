// @vitest-environment jsdom
/** What a person met on an ordinary day: a key whose last day ended the evening before, and a daily table cut off on a phone. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import Dashboard from "@/app/page";
import { POST } from "@/app/portal/[slug]/sign/[id]/submit/route";
import { AccessPanel } from "@/components/AccessPanel";
import { readSignDraft } from "@/lib/esign";

const server = vi.hoisted(() => ({ me: vi.fn(), access: vi.fn(), createKey: vi.fn(), kpis: vi.fn(), connections: vi.fn(), runs: vi.fn() }));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...server } };
});
vi.mock("next/headers", () => ({ cookies: async () => ({ get: () => undefined }) }));
vi.mock("next/link", () => ({ default: (props: React.AnchorHTMLAttributes<HTMLAnchorElement>) => <a {...props} /> }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;

beforeEach(() => {
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  for (const mock of Object.values(server)) mock.mockReset();
  server.me.mockResolvedValue({ role: "admin", account: "Alpha", slug: "alpha", downloads: true });
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  document.getElementById("announcer")?.remove();
});

const mount = async (node: React.ReactNode) => {
  await act(async () => root.render(node));
  await act(async () => new Promise((done) => setTimeout(done, 90)));
};

describe("a key with a last day", () => {
  it("says which time zone the day was chosen in", async () => {
    server.access.mockResolvedValue({ keys: [], portal_url: null, can_connect_store: false, can_add_client: false, stores: [], disconnected: [], connections: [] });
    server.createKey.mockResolvedValue({ id: "k1", label: "contractor", role: "viewer", key: "aah_new" });
    await mount(<AccessPanel />);
    const label = host.querySelector<HTMLInputElement>('input[name="label"]') as HTMLInputElement;
    const day = host.querySelector<HTMLInputElement>('input[name="stops_on"]') as HTMLInputElement;
    label.value = "contractor";
    day.value = "2099-01-31";
    await act(async () => (day.closest("form") as HTMLFormElement).requestSubmit());
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    expect(server.createKey).toHaveBeenCalledWith("contractor", "viewer", { stops_on: "2099-01-31", time_zone: zone });
  });
});

describe("the daily table and the sync log", () => {
  it("can each say that they scroll sideways", async () => {
    server.connections.mockResolvedValue({ connections: [] });
    server.runs.mockResolvedValue({ runs: [] });
    server.kpis.mockReturnValue(new Promise(() => undefined));
    await mount(<Dashboard />);
    const log = host.querySelector('[aria-label="Sync log, scrollable"]') as HTMLElement;
    expect(log.previousElementSibling?.textContent).toBe("Scroll the table sideways for more columns.");
  });
});

describe("a decline pressed after the portal session ended", () => {
  it("keeps what was typed for after the sign in", async () => {
    const form = new FormData();
    form.set("intent", "decline");
    form.set("reason", "The price is wrong");
    const request = new Request("http://alpha.localhost/sign/x/submit", { method: "POST", body: form, headers: { origin: "http://alpha.localhost", host: "alpha.localhost" } });
    const response = await POST(request, { params: Promise.resolve({ slug: "alpha", id: "00000000-0000-4000-8000-000000000001" }) });
    expect(response.headers.get("location")).toBe(`/?error=4&next=${encodeURIComponent("/sign/00000000-0000-4000-8000-000000000001")}`);
    const cookie = response.headers.get("set-cookie") ?? "";
    expect(readSignDraft(decodeURIComponent(cookie.slice(cookie.indexOf("=") + 1, cookie.indexOf(";"))))).toEqual({ name: "", agreed: false, reason: "The price is wrong", unsent: true });
    expect(cookie).toContain("Max-Age=900");
  });
});
