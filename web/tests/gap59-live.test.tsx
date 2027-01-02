// @vitest-environment jsdom
/** Leaving a page does not make what was sent from it twice, and a kept receipt can be opened. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ReceiptsSection } from "@/components/operations/ReceiptsSection";
import { TextingPanel } from "@/components/TextingPanel";
import { api } from "@/lib/api";

vi.mock("next/link", () => ({ default: (props: React.AnchorHTMLAttributes<HTMLAnchorElement>) => <a {...props} /> }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;
let posted: string[];
let reads: number;
let release: () => void;
let receipts: unknown[];
let downloads: boolean;

const texting = { can_send: true, brands: [], campaigns: [], numbers: [{ number: "+15550001111", brand_id: "acme", campaign_id: "x" }], opt_ins: 0, opt_outs: 0, consents: [], messages: [], inbound: [], older_texts: false, older_replies: false };
const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  posted = [];
  reads = 0;
  receipts = [];
  downloads = true;
  const held = new Promise<void>((done) => (release = done));
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const path = new URL(url).pathname;
    if (path === "/api/me") return json({ role: "admin", account: "Alpha", slug: "alpha", downloads });
    if (init?.method === "POST") {
      posted.push(`${path} ${String(init.body ?? "")}`);
      await held;
      return json({ state: "queued", segments: 1 });
    }
    if (path === "/api/sms") return (reads++, json(texting));
    if (path === "/api/receipts") return json({ receipts, skipped: [], older: false });
    if (path.endsWith("/file")) return new Response("PNG", { status: 200 });
    return json({});
  });
  window.scrollBy = vi.fn() as unknown as typeof window.scrollBy;
  Element.prototype.scrollIntoView = () => undefined;
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});
afterEach(() => {
  release();
  act(() => root.unmount());
  host.remove();
  document.getElementById("announcer")?.remove();
  vi.unstubAllGlobals();
});

const wait = () => act(async () => new Promise((done) => setTimeout(done, 60)));
const show = async (page: React.ReactElement) => {
  await act(async () => root.render(page));
  await wait();
};
const leave = async () => {
  await act(async () => root.unmount());
  root = createRoot(host);
};
const sendText = async () => {
  const form = host.querySelector<HTMLFormElement>('form[aria-label="Send a text"]') ?? [...host.querySelectorAll("form")].find((f) => f.querySelector('[name="to"]') && f.querySelector('[name="text"]'))!;
  const from = form.querySelector<HTMLSelectElement | HTMLInputElement>('[name="from"]')!;
  if (from instanceof HTMLInputElement) from.value = "+15550001111";
  form.querySelector<HTMLInputElement>('[name="to"]')!.value = "+12025550141";
  form.querySelector<HTMLTextAreaElement>('[name="text"]')!.value = "Your refund is on its way.";
  await act(async () => form.requestSubmit());
  await wait();
};

describe("a text still on its way when the page is left", () => {
  it("is not sent again by typing it once more, and the lists are read when it is done", async () => {
    await show(<TextingPanel />);
    await sendText();
    await leave();
    await show(<TextingPanel />);
    await sendText();
    expect(posted).toHaveLength(1);
    const before = reads;
    await act(async () => release());
    await wait();
    expect(reads).toBeGreaterThan(before);
  });
});

describe("the same change asked for while it is on its way", () => {
  it("is one request, and another change is its own", async () => {
    const a = api.removeReceipt("one"), b = api.removeReceipt("one"), c = api.removeReceipt("two");
    await wait();
    expect(posted).toHaveLength(2);
    release();
    await Promise.all([a, b, c]);
    await api.removeReceipt("one");
    expect(posted).toHaveLength(3);
  });
});

describe("a receipt whose file is kept", () => {
  const receipt = { id: "r1", name: "paper.png", source: "upload", fields: {}, problems: [], status: "ok", filed_path: null, filed_link: null, filing_problem: null, vendor: "Paper Shop", receipt_date: "2026-12-20", currency: "USD", readable: true, has_file: true, created_at: "2026-12-20T00:00:00Z" };
  const button = () => host.querySelector<HTMLButtonElement>('[aria-label="Download the file: paper.png"]');

  it("can be downloaded", async () => {
    receipts = [receipt];
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    URL.createObjectURL = vi.fn(() => "blob:x");
    URL.revokeObjectURL = vi.fn();
    await show(<ReceiptsSection canRun={false} />);
    await act(async () => button()!.click());
    await wait();
    expect(click).toHaveBeenCalled();
    click.mockRestore();
  });

  it("offers nothing to a key with downloads off, or for a receipt with no file", async () => {
    receipts = [receipt];
    await show(<ReceiptsSection canRun files={false} />);
    expect(host.textContent).toContain("paper.png");
    expect(button()).toBeNull();
    await leave();
    receipts = [{ ...receipt, has_file: false }];
    await show(<ReceiptsSection canRun />);
    expect(button()).toBeNull();
  });
});
