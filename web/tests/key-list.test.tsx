// @vitest-environment jsdom
/** The access page: a refused limit is said under its own box, and a key past its last day is marked in the list. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AccessPanel } from "@/components/AccessPanel";
import { ApiError } from "@/lib/api";

const server = vi.hoisted(() => ({ me: vi.fn(), access: vi.fn(), createKey: vi.fn() }));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...server } };
});

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;
const key = (id: string, label: string, more: object = {}) => ({ id, label, role: "viewer", created_at: "2026-01-05T10:00:00+00:00", revoked_at: null, current: false, stops_on: null, downloads: true, reports_from: null, ...more });

beforeEach(async () => {
  window.localStorage.clear();
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  for (const mock of Object.values(server)) mock.mockReset();
  server.me.mockResolvedValue({ role: "admin", account: "Alpha Outfitters", slug: "alpha" });
  server.access.mockResolvedValue({
    stores: [], connections: [], portal_url: null, can_connect_store: false, can_add_client: false,
    keys: [key("1", "contractor", { stops_on: "2026-01-31", expired: true }), key("2", "auditor", { stops_on: "2099-01-31", expired: false })],
  });
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  await act(async () => root.render(<AccessPanel />));
  await act(async () => undefined);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
});

const box = (name: string) => host.querySelector<HTMLInputElement>(`[name="${name}"]`) as HTMLInputElement;
async function make() {
  box("label").value = "accountant";
  await act(async () => [...host.querySelectorAll("button")].find((b) => b.textContent === "Make key")?.click());
  await act(async () => undefined);
}

describe("a refused new key", () => {
  it.each([
    ["stops_on", "That last day has already passed."],
    ["stops_on", "Last day it works: write a date."],
    ["reports_from", "Reports from month: write the month as year and month, like 2026-03."],
    ["label", "Say who the key is for."],
  ])("is said under %s: %s", async (field, sentence) => {
    server.createKey.mockRejectedValue(new ApiError(422, sentence));
    await make();
    const marked = [...host.querySelectorAll('[aria-invalid="true"]')].map((e) => e.getAttribute("name"));
    expect(marked).toEqual([field]);
    expect(host.querySelector(`#access-problem-${field}`)?.textContent).toContain(sentence);
  });
});

describe("the list of keys", () => {
  it("marks a key past its last day, and only that one", () => {
    const rows = [...host.querySelectorAll("li")].map((li) => li.textContent ?? "");
    expect(rows.find((r) => r.includes("contractor"))).toContain("Expired");
    expect(rows.find((r) => r.includes("auditor"))).not.toContain("Expired");
  });
});
