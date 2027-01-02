// @vitest-environment jsdom
/** Review round 61: a download that fails says no file arrived, never that it may have been done. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ReceiptsSection } from "@/components/operations/ReceiptsSection";

vi.mock("next/link", () => ({ default: (props: React.AnchorHTMLAttributes<HTMLAnchorElement>) => <a {...props} /> }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;
let failure: () => Response | Promise<Response>;

const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
const receipt = { id: "r1", name: "march.pdf", source: "upload", status: "confirmed", fields: {}, problems: [], has_file: true, created_at: "2027-01-02T08:00:00Z" };

beforeEach(async () => {
  window.localStorage.clear();
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  vi.stubGlobal("fetch", async (url: string) => {
    const path = new URL(url).pathname;
    if (path === "/api/me") return json({ role: "admin", account: "Alpha", slug: "alpha", downloads: true });
    if (path === "/api/receipts") return json({ receipts: [receipt], skipped: [], older: false });
    if (path === "/api/receipts/export" || path.endsWith("/file")) return failure();
    return json({});
  });
  window.scrollBy = vi.fn() as unknown as typeof window.scrollBy;
  Element.prototype.scrollIntoView = () => undefined;
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  await act(async () => root.render(<ReceiptsSection canRun />));
  await act(async () => new Promise((done) => setTimeout(done, 60)));
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
  document.getElementById("announcer")?.remove();
  vi.unstubAllGlobals();
});

const press = async (words: string) => {
  const button = [...host.querySelectorAll("button")].find((b) => b.textContent === words);
  expect(button, words).toBeDefined();
  await act(async () => button?.click());
  await act(async () => new Promise((done) => setTimeout(done, 60)));
};
const alerts = () => [...host.querySelectorAll('[role="alert"]')].map((a) => a.textContent).join(" ");

describe.each(["Download the receipts as CSV", "Download the file"])("%s", (words) => {
  it.each([
    ["the connection is gone", () => Promise.reject(new TypeError("Failed to fetch"))],
    ["the server is busy", () => new Response(JSON.stringify({ detail: "The server is busy." }), { status: 503, headers: { "Content-Type": "application/json" } })],
  ])("failing because %s is not said to have perhaps happened", async (_, answer) => {
    failure = answer;
    await press(words);
    expect(alerts()).not.toBe("");
    expect(alerts()).not.toContain("may have been done");
    expect(host.textContent).not.toContain("may have been done");
  });
});
