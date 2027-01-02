// @vitest-environment jsdom
/**
 * Round 52: the Role list kept "Admin" after an admin key was made, so a client's key typed next was an admin key too; and a table cut off on a
 * phone said nothing about scrolling. The server is a stand-in.
 */
import { readFileSync, readdirSync } from "node:fs";
import path from "node:path";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AccessPanel } from "@/components/AccessPanel";

const server = vi.hoisted(() => ({ me: vi.fn(), access: vi.fn(), createKey: vi.fn() }));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...server } };
});

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  for (const mock of Object.values(server)) mock.mockReset();
  server.me.mockResolvedValue({ role: "admin", account: "Alpha Outfitters", slug: "alpha" });
  server.access.mockResolvedValue({ portal_url: null, can_connect_store: false, can_add_client: false, keys: [], stores: [] });
  server.createKey.mockImplementation(async (label: string, role: string) => ({ label, key: "aah_new", role }));
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
});

const field = <T extends HTMLElement>(name: string) => host.querySelector(`[name="${name}"]`) as T;
const make = async (label: string, role?: string) => {
  await act(async () => {
    field<HTMLInputElement>("label").value = label;
    const list = field<HTMLSelectElement>("role");
    if (role) {
      list.value = role;
      list.dispatchEvent(new Event("change", { bubbles: true }));
    }
    [...host.querySelectorAll("button")].find((b) => b.textContent === "Make key")?.click();
  });
  await act(async () => undefined);
};

describe("the Role list of a new key", () => {
  it("goes back to Viewer once a key is made, and the shown key says what it can do", async () => {
    await act(async () => root.render(<AccessPanel />));
    await act(async () => undefined);
    await make("Ana", "admin");
    expect(server.createKey).toHaveBeenLastCalledWith("Ana", "admin");
    expect(host.textContent).toContain("Key for Ana. Its role is Admin.");
    expect(field<HTMLSelectElement>("role").value).toBe("viewer");
    await make("Bakery owner");
    expect(server.createKey).toHaveBeenLastCalledWith("Bakery owner", "viewer");
    expect(JSON.parse(window.sessionStorage.getItem("draft:key") ?? "null")).toBeNull();
  });

  it("keeps the choice when the key was not made", async () => {
    server.createKey.mockRejectedValueOnce(new Error("refused"));
    await act(async () => root.render(<AccessPanel />));
    await act(async () => undefined);
    await make("Ana", "operator");
    expect(field<HTMLSelectElement>("role").value).toBe("operator");
  });
});

describe("every table on the site", () => {
  const web = path.resolve(__dirname, "..");
  const pages = ["app", "components"].flatMap((folder) =>
    readdirSync(path.join(web, folder), { recursive: true, encoding: "utf8" })
      .filter((name) => name.endsWith(".tsx"))
      .map((name) => path.join(folder, name)),
  );

  it("sits in the wrapper that says when it scrolls sideways", () => {
    const bare = pages.filter((name) => {
      if (name.endsWith("WideTable.tsx")) return false;
      const text = readFileSync(path.join(web, name), "utf8");
      return text.split("<table").length > text.split("<WideTable").length;
    });
    expect(pages.length).toBeGreaterThan(20);
    expect(bare).toEqual([]);
  });
});
