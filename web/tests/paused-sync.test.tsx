// @vitest-environment jsdom
/** A connection the clock stopped reading says so on the dashboard, and a key that may sync can switch it back on. The server is a stand-in. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import Dashboard from "@/app/page";
import { ApiError } from "@/lib/api";

const server = vi.hoisted(() => ({ me: vi.fn(), kpis: vi.fn(), connections: vi.fn(), runs: vi.fn(), resumeSync: vi.fn() }));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...server } };
});
vi.mock("next/link", () => ({ default: (props: React.AnchorHTMLAttributes<HTMLAnchorElement>) => <a {...props} /> }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const PAUSED = "Automatic sync of Books is paused: it failed 8 times in a row.";
const connection = (paused_reason: string | null) => ({ id: "c1", platform: "odoo", external_account: "books", display_name: "Books", status: "active", token_expires_at: null, paused_reason });
let host: HTMLDivElement;
let root: Root;

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  for (const mock of Object.values(server)) mock.mockReset();
  server.me.mockResolvedValue({ role: "operator", account: "Alpha Outfitters", slug: "alpha" });
  server.kpis.mockResolvedValue({ window_days: 7, metrics: [], today: "2026-12-30", last_synced_at: null, points: [], earlier_points: [] });
  server.connections.mockResolvedValue({ connections: [connection("it failed 8 times in a row")] });
  server.runs.mockResolvedValue({ runs: [] });
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
});

const mount = async () => {
  await act(async () => root.render(<Dashboard />));
  await act(async () => undefined);
};
const resume = () => [...host.querySelectorAll("button")].find((b) => b.getAttribute("aria-label") === "Resume the sync of Books");
const press = async () => {
  expect(resume()).toBeDefined();
  await act(async () => resume()?.click());
  await act(async () => undefined);
};

describe("a paused schedule on the dashboard", () => {
  it("is said with its reason, and Resume switches it back on", async () => {
    server.resumeSync.mockImplementation(async () => {
      server.connections.mockResolvedValue({ connections: [connection(null)] });
      return { id: "c1", resumed: true };
    });
    await mount();
    expect(host.textContent).toContain(PAUSED);
    await press();
    expect(server.resumeSync).toHaveBeenCalledWith("c1");
    expect(host.textContent).not.toContain(PAUSED);
  });

  it("keeps the notice and says why when the server will not resume it", async () => {
    server.resumeSync.mockRejectedValue(new ApiError(409, "This connection is not active, so there is nothing to resume."));
    await mount();
    await press();
    expect(host.textContent).toContain(PAUSED);
    expect(host.textContent).toContain("This connection is not active, so there is nothing to resume.");
  });

  it("is read by a viewer key, which is offered no button", async () => {
    server.me.mockResolvedValue({ role: "viewer", account: "Alpha Outfitters", slug: "alpha" });
    await mount();
    expect(host.textContent).toContain(PAUSED);
    expect(resume()).toBeUndefined();
  });

  it("says nothing of a connection that is being read", async () => {
    server.connections.mockResolvedValue({ connections: [connection(null)] });
    await mount();
    expect(host.textContent).not.toContain("is paused");
  });
});
