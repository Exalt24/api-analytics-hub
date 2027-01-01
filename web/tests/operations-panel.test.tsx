// @vitest-environment jsdom
import { createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { act } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const calls = vi.hoisted(() => ({
  me: vi.fn(),
  tools: vi.fn(),
  connectTool: vi.fn(),
  disconnectTool: vi.fn(),
  shipments: vi.fn(),
  addShipment: vi.fn(),
  receipts: vi.fn(),
  addReceipt: vi.fn(),
  readInbox: vi.fn(),
  confirmReceipt: vi.fn(),
  ads: vi.fn(),
  newAdPlan: vi.fn(),
  applyAdPlan: vi.fn(),
  createCampaign: vi.fn(),
  setAdStatus: vi.fn(),
  setSpendCap: vi.fn(),
  comments: vi.fn(),
  saveCommentRules: vi.fn(),
  sweepComments: vi.fn(),
  resolveComment: vi.fn(),
  disputes: vi.fn(),
  readDisputes: vi.fn(),
  saveDisputeFacts: vi.fn(),
}));

vi.mock("@/lib/api", async (original) => ({ ...(await original<typeof import("@/lib/api")>()), api: calls }));

import { OperationsPanel } from "@/components/operations/OperationsPanel";

const PLAN = {
  id: "p1",
  since: "2026-01-01",
  until: "2026-01-14",
  currency: "USD",
  stats: [{ ad_id: "a1", adset_id: "s1", label: "LOSER", reason: "no sale", rank: null, spend: 4000, purchases: 0, roas_bp: null }],
  actions: [{ key: "k1", kind: "PAUSE_AD", object_id: "a1", before: "ACTIVE", after: "PAUSED", reason: "no sale" }],
  notes: [],
  campaigns: [],
  trigger: "person",
  created_at: "2026-01-15T00:00:00Z",
  applied_at: null,
};

let root: Root;
let box: HTMLDivElement;

async function show(role: "viewer" | "operator" | "admin", over: { downloads?: boolean } = {}) {
  calls.me.mockResolvedValue({ role, account: "Test account", slug: "test", ...over });
  window.localStorage.setItem("apiKey", "test-key-0000000");
  await act(async () => root.render(createElement(OperationsPanel)));
  await act(async () => new Promise((done) => setTimeout(done, 0)));
}

const press = async (label: string) => {
  const button = [...box.querySelectorAll("button")].find((b) => b.textContent === label);
  expect(button, label).toBeTruthy();
  await act(async () => button!.click());
};

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  window.localStorage.clear();
  calls.tools.mockResolvedValue({ tools: [{ tool: "track17", label: "17TRACK", does: "follows parcels", fields: [{ key: "key", label: "API key", secret: true }], connected: null }] });
  calls.shipments.mockResolvedValue({ shipments: [] });
  calls.receipts.mockResolvedValue({ receipts: [] });
  calls.ads.mockResolvedValue({ plan: PLAN, daily: false, writes: [] });
  calls.comments.mockResolvedValue({ rules: {}, auto: false, done: [], queue: [{ comment_id: "c1", message: "how much", reason: "price question", suggested: "reply", suggested_reply: "See the link.", created_at: "2026-01-15" }] });
  calls.disputes.mockResolvedValue({ queue: [], stats: { total: 0, win_rate_pct: null, at_stake: {} }, evidence: {}, stores: [] });
  calls.applyAdPlan.mockResolvedValue({ dry_run: false, writes: [{ outcome: "APPLIED" }] });
  calls.resolveComment.mockResolvedValue({ status: "DONE" });
  box = document.body.appendChild(document.createElement("div"));
  root = createRoot(box);
});

afterEach(async () => {
  await act(async () => root.unmount());
  box.remove();
  vi.clearAllMocks();
});

describe("the operations page", () => {
  it("offers a viewer nothing that changes anything", async () => {
    await show("viewer");
    const offered = [...box.querySelectorAll("button")].map((b) => b.textContent);
    for (const label of ["Follow order", "Read receipt", "Make a plan", "Yes, apply it", "Post reply", "Save rules"]) expect(offered).not.toContain(label);
    expect(calls.tools).not.toHaveBeenCalled();
    expect(box.textContent).toContain("how much");
  });

  it("changes the ad account only on the press that says so", async () => {
    await show("admin");
    expect(box.textContent).toContain("Pause ad a1");
    expect(calls.applyAdPlan).not.toHaveBeenCalled();
    await press("Yes, apply it");
    expect(calls.applyAdPlan).toHaveBeenCalledWith("p1");
    expect(box.textContent).toContain("Changes applied: 1.");
  });

  it("offers no receipts file to a key without file downloads", async () => {
    calls.receipts.mockResolvedValue({ receipts: [{ id: "r1", name: "a.pdf", source: "upload", fields: {}, problems: [], status: "ok", filed_path: null, filed_link: null, filing_problem: null, vendor: "Acme", created_at: "2026-01-15" }] });
    await show("operator", { downloads: false });
    expect(box.textContent).toContain("a.pdf");
    expect([...box.querySelectorAll("button")].map((b) => b.textContent)).not.toContain("Download the receipts as CSV");
  });

  it("empties the follow order boxes once the order is saved, followed or not", async () => {
    calls.addShipment.mockResolvedValue({ order_id: "KB-1001", status: "pending", note: "Waiting: connect 17TRACK." });
    await show("operator");
    const form = box.querySelector<HTMLFormElement>('form[aria-label="Follow an order"]')!;
    const at = (name: string) => form.elements.namedItem(name) as HTMLInputElement;
    at("order_id").value = "KB-1001";
    at("tracking_number").value = "1Z999AA10123456784";
    await press("Follow order");
    expect(box.textContent).toContain("Order KB-1001 is saved. Waiting: connect 17TRACK.");
    expect([at("order_id").value, at("tracking_number").value]).toEqual(["", ""]);
  });

  it("posts the suggested reply only when a person presses it", async () => {
    await show("operator");
    expect(calls.resolveComment).not.toHaveBeenCalled();
    await press("Post reply");
    expect(calls.resolveComment).toHaveBeenCalledWith("c1", "reply", "See the link.");
  });
});

describe("a receipt refused", () => {
  // a real press leaves the button holding the focus, which is where the keyboard stayed
  const pressFocused = async (label: string) => {
    [...box.querySelectorAll("button")].find((b) => b.textContent === label)!.focus();
    await press(label);
  };
  const choose = (file: File | undefined) => {
    const input = box.querySelector<HTMLInputElement>('input[type="file"][name="file"]')!;
    Object.defineProperty(input, "files", { configurable: true, value: file ? [file] : [] });
    return input;
  };

  it.each([
    ["no file chosen", undefined],
    ["an empty file", new File([], "a.pdf")],
  ])("puts the keyboard on the file box: %s", async (_what, file) => {
    await show("admin");
    const input = choose(file);
    await pressFocused("Read receipt");
    expect(document.activeElement).toBe(input);
    expect(input.getAttribute("aria-invalid")).toBe("true");
  });

  it("does the same when the server says the file is not a receipt it can read", async () => {
    const { ApiError } = await import("@/lib/api");
    calls.addReceipt.mockRejectedValue(new ApiError(422, "That is not a picture or PDF."));
    await show("admin");
    const input = choose(new File(["x"], "a.pdf"));
    await pressFocused("Read receipt");
    await act(async () => new Promise((done) => setTimeout(done, 20)));
    expect(document.activeElement).toBe(input);
  });
});

describe("keyword boxes", () => {
  it("takes a new line as the end of a word, like a comma", async () => {
    calls.saveCommentRules.mockResolvedValue({ auto: false });
    await show("admin");
    box.querySelector<HTMLTextAreaElement>('textarea[name="hide_keywords"]')!.value = "spam, scam\nfake";
    await press("Save rules");
    expect(calls.saveCommentRules.mock.calls[0]?.[0]).toMatchObject({ hide_keywords: ["spam", "scam", "fake"] });
  });
});
