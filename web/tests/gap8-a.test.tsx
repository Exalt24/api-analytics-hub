// @vitest-environment jsdom
/** The gaps the eighth review round found on the dashboard, the report form and the Operations page. The server is a stand-in. */
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import Dashboard from "@/app/page";
import { AccessPanel } from "@/components/AccessPanel";
import { OperationsPanel } from "@/components/operations/OperationsPanel";
import { ReportsPanel } from "@/components/ReportsPanel";
import { ApiError } from "@/lib/api";

const calls = vi.hoisted(() => ({
  me: vi.fn(), kpis: vi.fn(), connections: vi.fn(), runs: vi.fn(), mailSchedule: vi.fn(), tools: vi.fn(), shipments: vi.fn(), addShipment: vi.fn(), removeShipment: vi.fn(),
  receipts: vi.fn(), addReceipt: vi.fn(), readInbox: vi.fn(), confirmReceipt: vi.fn(), editReceipt: vi.fn(), removeReceipt: vi.fn(), dismissSkipped: vi.fn(),
  ads: vi.fn(), newAdPlan: vi.fn(), applyAdPlan: vi.fn(), createCampaign: vi.fn(), setAdStatus: vi.fn(), setSpendCap: vi.fn(),
  comments: vi.fn(), saveCommentRules: vi.fn(), sweepComments: vi.fn(), resolveComment: vi.fn(), unhideComment: vi.fn(),
  disputes: vi.fn(), readDisputes: vi.fn(), saveDisputeFacts: vi.fn(), access: vi.fn(), createKey: vi.fn(),
}));
const account = vi.hoisted(() => ({ accountAction: vi.fn() }));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...calls } };
});
vi.mock("@/app/account-actions", () => account);
vi.mock("@/app/reports/actions", () => ({ exportCsvAction: vi.fn(), exportXlsxAction: vi.fn(), exportPdfAction: vi.fn(), createUploadUrlAction: vi.fn() }));
vi.mock("next/link", () => ({ default: (props: React.AnchorHTMLAttributes<HTMLAnchorElement>) => <a {...props} /> }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
globalThis.ResizeObserver ??= class {
  observe() {}
  unobserve() {}
  disconnect() {}
};

let root: Root;
let box: HTMLDivElement;

const STATS = { total: 0, win_rate_pct: null, at_stake: {} };

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.localStorage.setItem("apiKey", "test-key-0000000");
  for (const mock of [...Object.values(calls), account.accountAction]) mock.mockReset();
  calls.me.mockResolvedValue({ role: "admin", account: "Test account", slug: "test", downloads: true, reports_from: null });
  account.accountAction.mockResolvedValue({ state: "ok", role: "admin", downloads: true });
  calls.kpis.mockResolvedValue({ window_days: 7, metrics: [], today: "2026-12-30", last_synced_at: null, earlier_points: [], points: [] });
  calls.connections.mockResolvedValue({ connections: [] });
  calls.runs.mockResolvedValue({ runs: [] });
  calls.mailSchedule.mockResolvedValue({ available: true, mail_set: true, schedule: null, last_sent: null });
  calls.tools.mockResolvedValue({ tools: [] });
  calls.shipments.mockResolvedValue({ shipments: [] });
  calls.receipts.mockResolvedValue({ receipts: [], skipped: [] });
  calls.ads.mockResolvedValue({ plan: null, daily: false, writes: [] });
  calls.comments.mockResolvedValue({ rules: {}, auto: false, done: [], queue: [] });
  calls.disputes.mockResolvedValue({ queue: [], others: [], stats: STATS, evidence: {}, stores: [] });
  box = document.body.appendChild(document.createElement("div"));
  root = createRoot(box);
});

afterEach(async () => {
  await act(async () => root.unmount());
  box.remove();
});

const settle = () => act(async () => new Promise((done) => setTimeout(done, 0)));
async function show(node: React.ReactNode) {
  await act(async () => root.render(node));
  await settle();
  await settle();
}
const operations = () => show(createElement(OperationsPanel));
const named = (name: string) => [...box.querySelectorAll<HTMLElement>("button, summary")].find((b) => (b.getAttribute("aria-label") ?? b.textContent) === name);
async function press(name: string) {
  const found = named(name);
  expect(found, name).toBeTruthy();
  await act(async () => found!.click());
  await settle();
}
const form = (name: string) => box.querySelector<HTMLFormElement>(`form[aria-label="${name}"]`)!;
const field = (of: HTMLFormElement, name: string) => of.elements.namedItem(name) as HTMLInputElement;
async function submit(of: HTMLFormElement, values: Record<string, string> = {}) {
  for (const [name, value] of Object.entries(values)) field(of, name).value = value;
  await act(async () => {
    of.requestSubmit();
  });
  await settle();
  await settle();
}
const text = () => box.textContent ?? "";
const alerts = () => [...box.querySelectorAll('[role="alert"]')].map((a) => a.textContent);

describe("a key limited to reports from a later month", () => {
  it("is offered no earlier month on the dashboard", async () => {
    const thisMonth = new Date().toISOString().slice(0, 7);
    calls.me.mockResolvedValue({ role: "viewer", account: "Test account", slug: "test", reports_from: thisMonth });
    window.localStorage.setItem("dashboard-view", JSON.stringify({ days: 7, selected: null, month: "2020-01" }));
    await show(createElement(Dashboard));
    const months = [...box.querySelectorAll("select")].at(-1)!;
    expect([...months.options].map((o) => o.value)).toEqual(["", thisMonth]);
    expect(months.value).toBe("");
    expect(text()).toContain("This key sees reports from");
  });

  it("is not blamed on the Name box when a key it makes would allow downloads", async () => {
    calls.access.mockResolvedValue({ keys: [], stores: [], clients: [], portal_url: null });
    calls.createKey.mockRejectedValue(new ApiError(422, "Downloads are off for your key, so tick No file downloads for a key it makes."));
    await show(createElement(AccessPanel));
    const make = [...box.querySelectorAll("form")].find((f) => f.elements.namedItem("no_downloads"))!;
    await submit(make, { label: "Accountant" });
    expect(text()).toContain("tick No file downloads");
    expect(field(make, "label").getAttribute("aria-invalid")).toBeNull();
  });

  it("is told on the report form where its months start", async () => {
    account.accountAction.mockResolvedValue({ state: "ok", role: "viewer", downloads: true, reportsFrom: "2026-03" });
    await show(createElement(ReportsPanel));
    expect(box.querySelector("#month-limit")!.textContent).toContain("Any month from March 2026 up to this one.");
    expect(box.querySelector("#month")!.getAttribute("min")).toBe("2026-03");
  });
});

const ROW = { order_id: "#2001", tracking_number: "RR2", status: "tracking", tracking_status: null, note: null, task_status: null, task_id: "t1", customer_told: false, told_number: "RR1", needs: null, delivered_at: null, updated_at: "2026-12-30T10:00:00Z" };

describe("shipments", () => {
  it("can be followed with a carrier, edited, and removed, in a table a keyboard reaches", async () => {
    calls.shipments.mockResolvedValue({ shipments: [ROW] });
    calls.addShipment.mockResolvedValue({ order_id: "#2001", status: "tracking", note: null });
    calls.removeShipment.mockResolvedValue({ removed: "#2001" });
    await operations();
    const region = box.querySelector('[aria-label="Followed orders, scrollable"]')!;
    expect(region.getAttribute("role")).toBe("region");
    expect(region.getAttribute("tabindex")).toBe("0");
    expect(text()).toContain("No, they still have RR1");
    await submit(form("Edit order #2001"), { tracking_number: "RR3", carrier: "3011" });
    expect(calls.addShipment).toHaveBeenCalledWith({ order_id: "#2001", tracking_number: "RR3", carrier: 3011, was: "RR2" });
    await press("Yes, remove it: order #2001");
    expect(calls.removeShipment).toHaveBeenCalledWith("#2001");
  });

  it("says a run that failed as an error, not as done", async () => {
    calls.addShipment.mockResolvedValue({ order_id: "7", status: "pending", note: "17TRACK refused the key. Replace it under Connected tools." });
    await operations();
    await submit(form("Follow an order"), { order_id: "7", tracking_number: "RR123456789CN" });
    expect(alerts().join(" ")).toContain("Order 7 is saved. 17TRACK refused the key. Replace it under Connected tools.");
    expect(box.querySelector(".ok-note")).toBeNull();
  });
});

const QUEUED = { comment_id: "500_1", message: "How much is shipping to Cebu?", reason: "a question", suggested: "reply", suggested_reply: null, created_at: "2026-12-30" };
const SHORT = "How much is shipping to Cebu?";

describe("page comments", () => {
  beforeEach(() => {
    calls.comments.mockResolvedValue({
      rules: {}, auto: true, queue: [QUEUED],
      done: [
        { action: "HIDE", comment_id: "500_2", state: "done", at: "2026-12-30T10:00:00Z", message: "win http://spam.example", reply: null, error: null },
        { action: "REPLY", comment_id: "500_3", state: "done", at: "2026-12-30T09:00:00Z", message: "how much is the cap?", reply: "Twelve dollars.", error: null },
      ],
    });
  });

  it("marks the reply rules, not an empty box beside them, when a rule line is incomplete", async () => {
    await operations();
    const rules = form("Comment rules");
    field(rules, "reply_rules").focus();
    await submit(rules, { reply_rules: "shipping only" });
    expect(field(rules, "reply_rules").getAttribute("aria-invalid")).toBe("true");
    expect(field(rules, "hide_keywords").getAttribute("aria-invalid")).toBeNull();
    expect(calls.saveCommentRules).not.toHaveBeenCalled();
  });

  it("names every button by the comment's words", async () => {
    await operations();
    for (const name of ["Reply", "Post reply", "Hide or delete", "Hide it", "Delete it for good", "Leave it"]) expect(named(`${name}: ${SHORT}`), name).toBeTruthy();
  });

  it("names a leave and an empty reply for what they do, since neither sends anything to the Page", async () => {
    calls.resolveComment.mockImplementation(() => new Promise(() => undefined));
    await operations();
    await submit(form(`Reply to comment: ${SHORT}`), { text: "" });
    expect(text()).not.toContain("Sending to the Page");
    await press(`Leave it: ${SHORT}`);
    expect(text()).toContain("Taking it off the list");
    expect(text()).not.toContain("Sending to the Page");
  });

  it("says beside the comment that a reply was not posted, and keeps what was typed", async () => {
    calls.resolveComment.mockResolvedValue({ done: false, status: "FAILED", message: "The reply was not posted: Meta refused the key." });
    await operations();
    const reply = form(`Reply to comment: ${SHORT}`);
    await submit(reply, { text: "Fifty pesos." });
    const item = box.querySelector('[aria-label="Comments waiting"] li')!;
    expect(item.querySelector('[role="alert"]')!.textContent).toBe("The reply was not posted: Meta refused the key.");
    expect(item.querySelector("textarea")!.value).toBe("Fifty pesos.");
    expect(box.querySelector(".ok-note")).toBeNull();
  });

  it("lists what was written and hidden, and shows a hidden comment again", async () => {
    calls.unhideComment.mockResolvedValue({ done: true, message: "The comment is shown again." });
    await operations();
    expect(text()).toContain("Twelve dollars.");
    expect(text()).toContain("win http://spam.example");
    await press("Show it again: win http://spam.example");
    expect(calls.unhideComment).toHaveBeenCalledWith("500_2");
  });
});

const PLAN = {
  id: "p1", since: "2026-12-16", until: "2026-12-29", currency: "USD", trigger: "person", created_at: "2026-12-30T00:00:00Z", applied_at: null, notes: [],
  policy: { min_spend: 5000, dead_spend: 3000, budget_ceiling: 20000, dead_days: 7, min_purchases: 3, min_impressions: 1000, winner_roas_pct: 200 },
  stats: [
    { ad_id: "120001", adset_id: "99", label: "WINNER", reason: "ROAS 60000 bp over 14000 spend and 28 purchases", rank: 1, spend: 14000, purchases: 28, value: 84000, impressions: 9000, tail_spend: 7000, roas_bp: 60000 },
    { ad_id: "120002", adset_id: "99", label: "DEAD", reason: "spent 7000 in the last 7 days with no purchase", rank: null, spend: 14000, purchases: 0, value: 0, impressions: 9000, tail_spend: 7000, roas_bp: 0 },
  ],
  actions: [
    { key: "k1", kind: "PAUSE_AD", object_id: "120002", before: "ACTIVE", after: "PAUSED", reason: "spent 7000 in the last 7 days with no purchase" },
    { key: "k2", kind: "SCALE_ADSET", object_id: "99", before: "2000", after: "2400", reason: "winner ad 120001: ROAS 60000 bp" },
  ],
  names: { ads: { "120001": "Blue cap photo", "120002": "Red cap video" }, adsets: { "99": "Cap buyers" } },
  campaigns: [],
};

describe("the ad plan", () => {
  beforeEach(() => {
    calls.ads.mockResolvedValue({
      plan: PLAN, daily: false, currency: "USD",
      campaigns: [{ id: "c1", name: "Spring caps", status: "PAUSED", spend_cap: "500000" }],
      writes: [{ kind: "SET_STATUS", object_id: "c1", before: "ACTIVE", after: "PAUSED", outcome: "APPLIED", detail: "", at: "2026-12-30T10:00:00Z" }],
    });
  });

  it("speaks in dollars, names and sentences", async () => {
    calls.newAdPlan.mockResolvedValue({ ...PLAN });
    await operations();
    const shown = text();
    for (const words of ["Red cap video", "Cap buyers", "Spent $70.00 in the last 7 days with no sale.", "Pause ad Red cap video", "from $20.00 to $24.00", "Paused campaign Spring caps"]) {
      expect(shown).toContain(words);
    }
    for (const code of ["WINNER", "DEAD", " bp", "cents", "SET_STATUS", "120002"]) expect(shown).not.toContain(code);
    const make = form("Make an ad plan");
    expect(field(make, "min_spend").value).toBe("50.00");
    await submit(make, { min_spend: "50", dead_spend: "30.50" });
    expect(calls.newAdPlan).toHaveBeenCalledWith({ min_spend: 5000, dead_spend: 3050, budget_ceiling: 20000 }, 14, false, expect.objectContaining({ daily: false }));
    const region = box.querySelector('[aria-label="Ads ranked, scrollable"]')!;
    expect([region.getAttribute("role"), region.getAttribute("tabindex")]).toEqual(["region", "0"]);
  });

  it("puts another screen's limits and daily tick into boxes nobody typed in, once a stale press is refused", async () => {
    calls.ads.mockResolvedValue({ plan: PLAN, daily: true, currency: "USD", campaigns: [], writes: [] });
    await operations();
    const make = () => form("Make an ad plan");
    expect(field(make(), "daily").checked).toBe(true);
    calls.ads.mockResolvedValue({ plan: { ...PLAN, policy: { ...PLAN.policy, budget_ceiling: 2200 } }, daily: false, currency: "USD", campaigns: [], writes: [] });
    calls.newAdPlan.mockRejectedValueOnce(new ApiError(409, "The plan's limits were changed since you saw them. Check them and press Make a plan again."));
    await submit(make(), {});
    await settle();
    expect([field(make(), "budget_ceiling").value, field(make(), "daily").checked]).toEqual(["22.00", false]);
    calls.newAdPlan.mockResolvedValue({ ...PLAN });
    await submit(make(), {});
    expect(calls.newAdPlan).toHaveBeenLastCalledWith(expect.objectContaining({ budget_ceiling: 2200 }), 14, false, expect.objectContaining({ budget_ceiling: 2200, daily: false }));
  });

  it("marks the one amount box that is wrong in a spend cap and a new campaign", async () => {
    await operations();
    const cap = form("Spend cap of Spring caps");
    field(cap, "cap").focus();
    await submit(cap, { cap: "lots" });
    expect(field(cap, "cap").getAttribute("aria-invalid")).toBe("true");
    const made = form("New campaign");
    field(made, "name").focus();
    await submit(made, { name: "Autumn", cap: "lots" });
    expect(field(made, "cap").getAttribute("aria-invalid")).toBe("true");
    expect(field(made, "name").getAttribute("aria-invalid")).toBeNull();
    expect(calls.createCampaign).not.toHaveBeenCalled();
  });

  it("shows each campaign as it is now, with the button that fits", async () => {
    await operations();
    expect(text()).toContain("Spring caps (paused)");
    expect(named("Resume spending: Spring caps")).toBeTruthy();
    expect(named("Pause: Spring caps")).toBeFalsy();
    await submit(form("Spend cap of Spring caps"), { cap: "6000" });
    expect(calls.setSpendCap).toHaveBeenCalledWith("c1", 600000);
  });

  it("says that nothing was applied, and why", async () => {
    calls.applyAdPlan.mockResolvedValue({ dry_run: false, applied: 0, problems: ["Pausing ad Red cap video did not happen. Meta said: (#200) no ads_management"], writes: [] });
    await operations();
    await press("Yes, apply it");
    expect(alerts().join(" ")).toContain("Nothing was applied. Pausing ad Red cap video did not happen. Meta said: (#200) no ads_management");
    expect(box.querySelector(".ok-note")).toBeNull();
    expect(named("Yes, apply it")).toBeTruthy();
  });
});

const ITEM = {
  connection_id: "s", store: "shop.example", dispute_id: "d1", order_id: "9000000000002", order_name: "#1001", reason: "PRODUCT_NOT_RECEIVED", amount: 8000, currency: "USD",
  evidence_due_by: "2027-01-03T12:00:00Z", bucket: "ON_TRACK", hours_left: 78, contact_customer_first: false, have: ["order_confirmation"], missing: ["policy_url"],
  typed: { ordered_at: "2026-12-01", refunded_total: 1250 }, facts: { ordered_at: "2026-12-01", refunded_total: 1250, tracking_numbers: ["RR9"] },
};

describe("payment disputes", () => {
  beforeEach(() => {
    calls.disputes.mockResolvedValue({
      queue: [ITEM], evidence: {}, stores: [],
      others: [{ connection_id: "s", store: "shop.example", dispute_id: "d2", order_id: "2", order_name: "#1002", status: "UNDER_REVIEW", reason: "FRAUDULENT", amount: 5000, currency: "USD", finalized_on: null }],
      stats: { total: 2, win_rate_pct: null, at_stake: { USD: 13000 } },
    });
  });

  it("names the order and the day, and lists what is under review", async () => {
    await operations();
    const shown = text();
    expect(shown).toContain("order #1001");
    expect(shown).not.toContain("9000000000002");
    expect(shown).not.toContain("h left");
    expect(shown).toMatch(/Evidence due [^.]*2027[^.]*(GMT|UTC|[A-Z]{3,4})/);
    expect(shown).toContain("Under review by the bank");
    expect(shown).toContain("#1002");
    expect(shown).toContain("RR9");
    expect(named("Copy Order date for order #1001")).toBeTruthy();
  });

  it("says a typed date or count as noted, with the document still to attach, and never calls the list complete", async () => {
    const documents = ["order_confirmation", "delivery_proof", "refund_record", "customer_messages"];
    calls.disputes.mockResolvedValue({
      queue: [{ ...ITEM, have: ["avs_cvv"], missing: documents, noted: documents }], others: [], stats: STATS,
      evidence: { order_confirmation: "the order confirmation with the date, items and amount", avs_cvv: "the card checks" }, stores: [],
    });
    await operations();
    expect(text()).toContain("Still needed: the order confirmation with the date, items and amount");
    expect(text()).toContain("Noted: the order date. Still attach the order confirmation from the Shopify admin.");
    expect(text()).toContain("Noted: a delivery date. Still attach the carrier's proof of delivery from the Shopify admin.");
    expect(text()).toContain("Noted: the amount refunded. Still attach the refund record from the Shopify admin.");
    expect(text()).toContain("Noted: the number of messages. Still attach the messages themselves from the Shopify admin.");
    expect(text()).toContain("Held: the card checks.");
    expect(text()).not.toContain("complete");
  });

  it("shows a held time as a date and time, and a held plain date as it is", async () => {
    calls.disputes.mockResolvedValue({ queue: [{ ...ITEM, facts: { ordered_at: "2026-12-01", delivered_at: "2026-12-25T20:28:37.822876+00:00" } }], others: [], stats: STATS, evidence: {}, stores: [] });
    await operations();
    expect(text()).toContain("Order date: 2026-12-01");
    expect(text()).toMatch(/Delivery date: Dec 2[56], 2026/);
    expect(text()).not.toContain("T20:28:37");
  });

  it("shows the typed facts to change, takes money in dollars, and marks the box that is wrong", async () => {
    await operations();
    const facts = form("Facts for order #1001");
    expect(field(facts, "ordered_at").type).toBe("date");
    expect(field(facts, "policy_url").type).toBe("url");
    expect([field(facts, "ordered_at").value, field(facts, "refunded_total").value]).toEqual(["2026-12-01", "12.50"]);
    await submit(facts, { refunded_total: "abc" });
    const wrong = field(facts, "refunded_total");
    expect(wrong.getAttribute("aria-invalid")).toBe("true");
    expect(document.getElementById(wrong.getAttribute("aria-describedby")!)!.textContent).toBe("Refunded: write an amount like 12.50.");
    expect(calls.saveDisputeFacts).not.toHaveBeenCalled();
    // pressed again from inside the form, the same wrong box stays marked
    wrong.focus();
    await submit(facts);
    expect(wrong.getAttribute("aria-invalid")).toBe("true");
    expect(wrong.getAttribute("aria-describedby")).toBeTruthy();
    calls.saveDisputeFacts.mockRejectedValueOnce(new ApiError(422, "Policy link: write a web address that starts with https://."));
    await submit(facts, { refunded_total: "$12", policy_url: "not a link" });
    expect(field(facts, "policy_url").getAttribute("aria-invalid")).toBe("true");
    await submit(facts, { ordered_at: "", policy_url: "https://shop.example/refunds" });
    expect(calls.saveDisputeFacts).toHaveBeenLastCalledWith("s", "d1", { ordered_at: "", policy_url: "https://shop.example/refunds", refunded_total: 1200 }, { ordered_at: expect.anything(), policy_url: expect.anything(), refunded_total: expect.anything() });
  });

  it("keeps the held date when what was typed over it is not a date", async () => {
    await operations();
    const facts = form("Facts for order #1001");
    const ordered = field(facts, "ordered_at");
    // 31 November: the browser leaves such a box empty and says its input is bad
    Object.defineProperty(ordered, "validity", { configurable: true, get: () => ({ badInput: true }) });
    await submit(facts, { ordered_at: "" });
    expect(calls.saveDisputeFacts).not.toHaveBeenCalled();
    expect(ordered.getAttribute("aria-invalid")).toBe("true");
    expect(document.getElementById(ordered.getAttribute("aria-describedby")!)!.textContent).toBe("Order date: Finish the date, or clear it.");
  });
});

const RECEIPT = {
  id: "r1", name: "taxi.png", source: "upload", fields: { TOTAL: { amount: "180.00", confidence: 99 } }, problems: ["subtotal 80.00 less discount 0 plus tax 6.00 is 86.00, not the total 180.00"],
  status: "needs_review", filed_path: null, filed_link: null, filing_problem: null, vendor: "Taxi Co", receipt_date: "2026-12-20", currency: "USD", readable: true, created_at: "2026-12-30T00:00:00Z",
};

describe("receipts", () => {
  beforeEach(() => {
    calls.receipts.mockResolvedValue({
      receipts: [RECEIPT, { ...RECEIPT, id: "r2", name: "blur.png", fields: {}, problems: ["the reader could not read this file"], vendor: null, receipt_date: null, currency: null, readable: false }],
      skipped: [{ id: "k1", name: "photo.heic", reason: "This kind of file cannot be read. Send a PNG, JPEG, TIFF or PDF.", at: "2026-12-30T00:00:00Z" }],
    });
  });

  it("shows who, when and in which money, and offers no confirm for a file nothing was read from", async () => {
    await operations();
    for (const words of ["Taxi Co", "2026-12-20", "USD", "blur.png (Could not be read)", "photo.heic", "This kind of file cannot be read."]) expect(text()).toContain(words);
    expect(named("I checked it, confirm taxi.png")).toBeTruthy();
    expect(named("I checked it, confirm blur.png")).toBeFalsy();
  });

  it("corrects, removes and dismisses", async () => {
    calls.editReceipt.mockResolvedValue({ ...RECEIPT, status: "ok", problems: [] });
    calls.removeReceipt.mockResolvedValue({ removed: "r2" });
    calls.dismissSkipped.mockResolvedValue({ dismissed: "k1" });
    await operations();
    await submit(form("Correct taxi.png"), { TOTAL: "86.00" });
    expect(calls.editReceipt).toHaveBeenCalledWith("r1", { figures: { TOTAL: "86.00" }, seen: { TOTAL: "180.00", SUBTOTAL: "", TAX: "", DISCOUNT: "", vendor: "Taxi Co", receipt_date: "2026-12-20", currency: "USD" } });
    await press("I checked it, confirm taxi.png");
    expect(calls.confirmReceipt).toHaveBeenCalledWith("r1", { TOTAL: "180.00" });
    await press("Yes, remove it: blur.png");
    expect(calls.removeReceipt).toHaveBeenCalledWith("r2");
    await press("Dismiss photo.heic");
    expect(calls.dismissSkipped).toHaveBeenCalledWith("k1");
  });

  it("says a file that could not be read", async () => {
    calls.addReceipt.mockResolvedValue({ ...RECEIPT, readable: false, fields: {} });
    await operations();
    const read = form("Read a receipt");
    const file = field(read, "file");
    Object.defineProperty(file, "files", { value: [new File(["x"], "blur.png")], configurable: true });
    await submit(read);
    await settle();
    expect(alerts().join(" ")).toContain("blur.png could not be read.");
  });
});
