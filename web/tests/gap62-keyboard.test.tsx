// @vitest-environment jsdom
/** Review round 62: a retry says it is asking, and a press is named for what it really does. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MonthlyEmail } from "@/components/MonthlyEmail";
import { OperationsPanel } from "@/components/operations/OperationsPanel";
import { PublishPanel } from "@/components/PublishPanel";
import { TextingPanel } from "@/components/TextingPanel";

vi.mock("next/link", () => ({ default: (props: React.AnchorHTMLAttributes<HTMLAnchorElement>) => <a {...props} /> }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;
let answering: boolean;

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  answering = false;
  vi.stubGlobal("fetch", async (url: string) => {
    if (new URL(url).pathname === "/api/me") return new Response(JSON.stringify({ role: "admin", account: "Alpha", slug: "alpha", downloads: true }), { status: 200 });
    // refused at once the first time, and never answered when asked again
    if (answering) return new Promise<Response>(() => undefined);
    throw new TypeError("Failed to fetch");
  });
  window.scrollBy = vi.fn() as unknown as typeof window.scrollBy;
  Element.prototype.scrollIntoView = () => undefined;
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
  document.getElementById("announcer")?.remove();
  vi.unstubAllGlobals();
});

const wait = () => act(async () => new Promise((done) => setTimeout(done, 80)));

describe.each([
  ["Texting", <TextingPanel key="t" />],
  ["Publish", <PublishPanel key="p" />],
  ["Operations", <OperationsPanel key="o" />],
  ["the monthly email", <MonthlyEmail key="m" apiKey="aah_admin_key_1" writer />],
])("%s", (_, page) => {
  it("says it is loading while a retry is out", async () => {
    await act(async () => root.render(page));
    await wait();
    const again = [...host.querySelectorAll("button")].find((b) => b.textContent === "Try again");
    expect(again, host.textContent ?? "").toBeDefined();
    expect(host.textContent).not.toContain("Loading.");
    answering = true;
    await act(async () => again?.click());
    await wait();
    expect(host.textContent).toContain("Loading.");
  });
});
