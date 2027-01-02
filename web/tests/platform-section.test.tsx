// @vitest-environment jsdom
/** Connecting, re-keying and disconnecting a platform from the Access page. The server is a stand-in. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PlatformSection } from "@/components/PlatformSection";
import { ApiError, type PlatformAccount } from "@/lib/api";

const server = vi.hoisted(() => ({ platforms: vi.fn(), connectPlatform: vi.fn(), replaceCredentials: vi.fn(), disconnectStore: vi.fn() }));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...server } };
});

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const odoo = {
  platform: "odoo",
  label: "Odoo",
  metrics: ["orders"],
  fields: [
    { key: "base_url", label: "Server address", secret: false, hint: "", optional: false },
    { key: "database", label: "Database", secret: false, hint: "several databases only", optional: true },
    { key: "api_key", label: "API key", secret: true, hint: "", optional: false },
  ],
};

let host: HTMLDivElement;
let root: Root;
const onChanged = vi.fn();

beforeEach(() => {
  for (const mock of [...Object.values(server), onChanged]) mock.mockReset();
  server.platforms.mockResolvedValue({ platforms: [odoo, { platform: "shopify", label: "Shopify", metrics: [], fields: [] }] });
  onChanged.mockResolvedValue(true);
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
});

const shown = async (connections: PlatformAccount[] = []) => {
  await act(async () => root.render(<PlatformSection connections={connections} canKeep onChanged={onChanged} />));
  await act(async () => undefined);
};
const press = async (text: string) => {
  const button = [...host.querySelectorAll("button, summary")].find((b) => b.textContent === text) as HTMLElement | undefined;
  expect(button, text).toBeDefined();
  await act(async () => button?.click());
};
const put = async (selector: string, value: string) =>
  act(async () => {
    const field = host.querySelector<HTMLInputElement>(selector);
    expect(field, selector).not.toBeNull();
    const proto = field instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, "value")?.set?.call(field, value);
    field?.dispatchEvent(new Event(field instanceof HTMLSelectElement ? "change" : "input", { bubbles: true }));
  });
const fill = async (address: string, key: string) => {
  await put('[name="field-base_url"]', address);
  await put('[name="field-api_key"]', key);
};
const alert = () => host.querySelector('[role="alert"]')?.textContent;

describe("connecting a platform", () => {
  it("draws the platform's own boxes, keeps Shopify out of the list and sends what was typed", async () => {
    server.connectPlatform.mockResolvedValue({ account: "books.example.com" });
    await shown();
    expect([...host.querySelectorAll("option")].map((o) => o.textContent)).toEqual(["Choose a platform", "Odoo"]);
    await put("select", "odoo");
    await press("Connect account");
    expect(alert()).toBe("Give Server address, API key.");
    expect(server.connectPlatform).not.toHaveBeenCalled();
    await fill(" https://books.example.com ", "k-123456789");
    expect(host.querySelector<HTMLInputElement>('[name="field-api_key"]')?.type).toBe("password");
    await press("Connect account");
    expect(server.connectPlatform).toHaveBeenCalledWith("odoo", { base_url: "https://books.example.com", api_key: "k-123456789" }, "");
    expect(host.textContent).toContain("books.example.com is connected");
    expect(onChanged).toHaveBeenCalled();
  });

  it("says what the server said when the platform refuses", async () => {
    server.connectPlatform.mockRejectedValue(new ApiError(422, "The platform did not accept that: the key was refused.", ["api_key"]));
    await shown();
    await put("select", "odoo");
    await fill("https://books.example.com", "wrong");
    await press("Connect account");
    expect(alert()).toContain("the key was refused");
  });

  it("takes a new key alone on a replace, since the server holds the address", async () => {
    server.replaceCredentials.mockResolvedValue({ id: "c1" });
    await shown([{ id: "c1", platform: "odoo", account: "books.example.com", name: null }]);
    expect(host.querySelector("li form")?.textContent).toContain("Server address (leave empty to keep it)");
    await put('li form [name="field-api_key"]', "new-key-000");
    await press("Save credentials");
    expect(server.replaceCredentials).toHaveBeenCalledWith("c1", { api_key: "new-key-000" });
    await press("Save credentials");
    // the key itself is never kept: it is asked for, beside the form
    expect(host.querySelector('li [role="alert"]')?.textContent).toBe("Give API key.");
    // pressed again the line on screen does not change, so it is said aloud
    await press("Save credentials");
    await act(async () => new Promise((done) => setTimeout(done, 120)));
    expect(document.getElementById("announcer")?.textContent).toBe("Give API key.");
  });

  it("replaces the credentials of a connected account and disconnects it", async () => {
    server.replaceCredentials.mockResolvedValue({ id: "c1" });
    server.disconnectStore.mockResolvedValue({ figures_kept: true });
    await shown([{ id: "c1", platform: "odoo", account: "books.example.com", name: null }]);
    expect(host.querySelector('[aria-label="Connected accounts"]')?.textContent).toContain("books.example.com");
    await fill("https://books.example.com", "new-key-000");
    await press("Save credentials");
    expect(server.replaceCredentials).toHaveBeenCalledWith("c1", { base_url: "https://books.example.com", api_key: "new-key-000" });
    expect(host.textContent).toContain("are replaced");
    await press("Yes, disconnect it");
    expect(server.disconnectStore).toHaveBeenCalledWith("c1");
    expect(host.textContent).toContain("Its saved figures are kept.");
  });
});
