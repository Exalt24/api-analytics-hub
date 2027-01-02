// @vitest-environment jsdom
/** The three ways into a Shopify store on the Access page, and what the page says about the one it kept. The server is a stand-in. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AccessPanel } from "@/components/AccessPanel";
import { ApiError } from "@/lib/api";

const server = vi.hoisted(() => ({ me: vi.fn(), access: vi.fn(), connectStore: vi.fn(), replaceStoreToken: vi.fn() }));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...server } };
});
vi.mock("next/link", () => ({ default: (props: React.AnchorHTMLAttributes<HTMLAnchorElement>) => <a {...props} /> }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;
const ACCESS = { portal_url: null, can_connect_store: true, can_add_client: false, keys: [], stores: [{ id: "c1", shop: "north.myshopify.com", name: null, sign_in: "access token" }] };
const KEPT = "Kept as a client ID and client secret. The connection asks Shopify for a new 24-hour token whenever it needs one.";

beforeEach(() => {
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  for (const mock of Object.values(server)) mock.mockReset();
  server.me.mockResolvedValue({ role: "admin", account: "Alpha Outfitters", slug: "alpha" });
  server.access.mockResolvedValue(ACCESS);
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
});

const mount = async () => {
  await act(async () => root.render(<AccessPanel />));
  await act(async () => undefined);
};
const press = async (name: string) => {
  const found = [...host.querySelectorAll("button, summary")].find((b) => (b.getAttribute("aria-label") ?? b.textContent) === name || b.textContent === name) as HTMLElement | undefined;
  expect(found, name).toBeDefined();
  await act(async () => found?.click());
};
const box = (name: string) => host.querySelector<HTMLInputElement>(`input[name="${name}"]`) as HTMLInputElement;
const put = async (name: string, value: string) =>
  act(async () => {
    expect(box(name), name).not.toBeNull();
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set?.call(box(name), value);
    box(name).dispatchEvent(new Event("input", { bubbles: true }));
  });
const wrong = (name: string) => box(name).getAttribute("aria-invalid") === "true";

describe("the ways into a Shopify store", () => {
  it("says beside each store how it signs in", async () => {
    await mount();
    expect(host.querySelector('[aria-label="Connected stores"]')?.textContent).toContain("Signs in with: access token");
  });

  it("connects with a client ID and secret, and says which kind was kept", async () => {
    server.connectStore.mockResolvedValue({ shop: "south.myshopify.com", kept: KEPT });
    await mount();
    await put("shop", "south.myshopify.com");
    await put("app_id", "the-client");
    await put("app_secret", "shpss_the_secret");
    await press("Connect store");
    expect(server.connectStore).toHaveBeenCalledWith("south.myshopify.com", { client_id: "the-client", client_secret: "shpss_the_secret" }, "");
    expect(host.textContent).toContain(`south.myshopify.com is connected. ${KEPT}`);
    expect(box("app_secret").value).toBe("");
  });

  it("asks for what is missing in the box it is missing from", async () => {
    await mount();
    await put("shop", "south.myshopify.com");
    await press("Connect store");
    expect(host.textContent).toContain("Paste the whole access token. Or give a client ID and client secret instead.");
    expect(wrong("token")).toBe(true);
    await put("app_id", "the-client");
    await press("Connect store");
    expect(wrong("app_secret")).toBe(true);
    await put("app_id", "");
    await put("app_refresh", "shprt_one");
    await press("Connect store");
    expect(wrong("app_id")).toBe(true);
    expect(server.connectStore).not.toHaveBeenCalled();
  });

  it.each([
    ["The platform did not accept that: Shopify did not take the client ID or client secret.", "app_secret"],
    ["The platform did not accept that: Shopify did not take the client ID: no app has that client ID.", "app_id"],
    ["The platform did not accept that: Shopify no longer takes the refresh token (invalid_grant).", "app_refresh"],
    ["That is a Shopify CLI token, not an access token of the store.", "token"],
    ["The platform did not accept that: This app is not installed on this store. Install it, then try again.", "shop"],
  ])("marks the box a refusal is about: %s", async (message, name) => {
    server.connectStore.mockRejectedValue(new ApiError(422, message));
    await mount();
    await put("shop", "south.myshopify.com");
    await put("app_id", "the-client");
    await put("app_secret", "the-secret");
    await press("Connect store");
    expect(wrong(name), name).toBe(true);
  });

  it("changes a store from a pasted token to what renews", async () => {
    server.replaceStoreToken.mockResolvedValue({ id: "c1", kept: KEPT });
    await mount();
    await press("Replace token of north.myshopify.com");
    await put("replace-id-c1", "the-client");
    await put("replace-secret-c1", "shpss_the_secret");
    await press("Save token");
    expect(server.replaceStoreToken).toHaveBeenCalledWith("c1", { client_id: "the-client", client_secret: "shpss_the_secret" });
    expect(host.textContent).toContain(`The token of north.myshopify.com is replaced. ${KEPT}`);
    // a screen reader hears the same sentences, not only the first one
    await vi.waitFor(() => expect(document.getElementById("announcer")?.textContent).toContain(KEPT));
  });
});
