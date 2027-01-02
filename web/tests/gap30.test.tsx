// @vitest-environment jsdom
/**
 * The thirtieth review, on screen: nothing is said as "not done" when no answer came back, a day read only in part is marked in the dashboard's
 * file, and the Signing page hands over the data its certificate says to keep. The server is a stand-in.
 */
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AdsSection } from "@/components/operations/AdsSection";
import { SigningPanel } from "@/components/SigningPanel";
import { SyncButton } from "@/components/SyncButton";
import { ApiError } from "@/lib/api";
import { byDay, daysCsv } from "@/lib/kpis";

const calls = vi.hoisted(() => ({
  me: vi.fn(), runs: vi.fn(), syncNow: vi.fn(), ads: vi.fn(), applyAdPlan: vi.fn(), signing: vi.fn(), certificate: vi.fn(), certificateData: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...calls } };
});
const saved = vi.hoisted(() => ({ saveText: vi.fn(), saveBlob: vi.fn() }));
vi.mock("@/lib/report/download", () => saved);
vi.mock("@/app/account-actions", () => ({ accountAction: vi.fn(async () => ({ state: "ok", role: "admin", downloads: true })) }));
vi.mock("next/link", () => ({ default: (props: React.AnchorHTMLAttributes<HTMLAnchorElement>) => <a {...props} /> }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root;
let box: HTMLDivElement;

beforeEach(() => {
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  for (const mock of [...Object.values(calls), ...Object.values(saved)]) mock.mockReset();
  calls.me.mockResolvedValue({ role: "admin", account: "Test account", slug: "test", downloads: true, reports_from: null });
  box = document.body.appendChild(document.createElement("div"));
  root = createRoot(box);
});
afterEach(async () => {
  await act(async () => root.unmount());
  box.remove();
});

const settle = () => act(async () => new Promise((done) => setTimeout(done, 20)));
async function show(node: React.ReactNode) {
  await act(async () => root.render(node));
  await settle();
  await settle();
}
const named = (name: string) => [...box.querySelectorAll<HTMLElement>("button, summary")].find((b) => (b.getAttribute("aria-label") ?? b.textContent) === name);
async function press(name: string) {
  const found = named(name);
  expect(found, name).toBeTruthy();
  await act(async () => found!.click());
  await settle();
}

const PLAN = {
  id: "p1", since: "2026-12-17", until: "2026-12-30", currency: "USD", policy: null, stats: [], notes: [], campaigns: [], names: { ads: {}, adsets: {} },
  actions: [{ kind: "SCALE_ADSET", object_id: "s1", before: "1000", after: "1200", key: "k" }], trigger: "press", created_at: "2026-12-31T00:00:00Z", applied_at: null,
};

describe("applying an ad plan", () => {
  beforeEach(() => calls.ads.mockResolvedValue({ plan: PLAN, daily: false, writes: [], currency: "USD" }));

  const apply = async (answer: Record<string, unknown>) => {
    calls.applyAdPlan.mockResolvedValue({ dry_run: false, writes: [], ...answer });
    await show(createElement(AdsSection, { canRun: true, canWrite: true }));
    await press("Yes, apply it");
    return [...box.querySelectorAll('[role="alert"]')].map((a) => a.textContent).join(" ");
  };

  it("does not say nothing was applied when a change got no answer", async () => {
    const said = await apply({ applied: 0, unknown: 1, problems: ["Changing the daily budget of ad set Shelves may or may not have happened. Make a new plan to see."] });
    expect(said).toContain("Changing the daily budget of ad set Shelves may or may not have happened.");
    expect(said).not.toContain("Nothing was applied");
  });

  it("does not count only the answered ones as if they were all", async () => {
    const said = await apply({ applied: 1, unknown: 1, problems: ["Pausing ad Cap may or may not have happened. Make a new plan to see."] });
    expect(said).toContain("Changes answered as applied: 1.");
    expect(said).not.toContain("not all");
  });
});

describe("Sync now with no answer", () => {
  const targets = [{ id: "c1", name: "north" }, { id: "c2", name: "south" }];
  const said = () => box.querySelector(".sync-msg")?.textContent ?? "";

  it("does not say nothing was started", async () => {
    calls.syncNow.mockRejectedValue(new TypeError("Failed to fetch"));
    const finished = vi.fn();
    await show(createElement(SyncButton, { targets, days: 7, onFinished: finished }));
    await press("Sync all now");
    expect(said()).toBe("No answer came back for north and south, so the sync may be running. Look at the sync log before pressing again.");
    expect(finished).toHaveBeenCalled();
  });

  it("keeps a refusal and an unanswered one apart", async () => {
    calls.syncNow.mockImplementation(async (id: string) => {
      if (id === "c1") throw new ApiError(409, "This connection is not active, so nothing was started.");
      throw new ApiError(502, "Bad Gateway");
    });
    await show(createElement(SyncButton, { targets, days: 7, onFinished: vi.fn() }));
    await press("Sync all now");
    expect(said()).toBe("Not started. north: This connection is not active, so nothing was started. No answer came back for south, so the sync may be running. Look at the sync log before pressing again.");
  });
});

describe("the dashboard's day file", () => {
  const points = ["2026-12-29", "2026-12-30", "2026-12-31"].map((observed_on) => ({ observed_on, metric_key: "orders", value_numeric: 5, currency: null }));
  const noteOf = (csv: string, day: string) => csv.split("\r\n").find((l) => l.startsWith(day))?.split(",").at(-1);

  it("marks a day not read in full, as it marks today", () => {
    const csv = daysCsv(byDay(points), "2027-01-01", points, "2026-12-30");
    expect([noteOf(csv, "2026-12-29"), noteOf(csv, "2026-12-30"), noteOf(csv, "2026-12-31")]).toEqual(["", "not read in full", "not read in full"]);
  });

  it("marks it when the file holds two currencies too", () => {
    const money = [...["USD", "EUR"].map((currency) => ({ observed_on: "2026-12-31", metric_key: "gross_sales", value_numeric: 500, currency })), { observed_on: "2026-12-31", metric_key: "orders", value_numeric: 2, currency: null }];
    expect(noteOf(daysCsv(byDay(money), "2027-01-01", money, "2026-12-31"), "2026-12-31")).toBe("not read in full");
  });
});

describe("a signed request on the Signing page", () => {
  it("hands over the certificate data its certificate says to keep", async () => {
    calls.signing.mockResolvedValue({ requests: [{ id: "r1", document_name: "terms.pdf", signer_name: "Ana", signer_email: "ana@example.test", status: "signed", created_at: "2026-12-30T00:00:00Z", expires_at: "2027-01-05T00:00:00Z", signed_at: "2026-12-31T00:00:00Z", client_link: null }] });
    calls.certificateData.mockResolvedValue({ text: '{"request_id":"r1"}', name: "certificate-r1.json" });
    await show(createElement(SigningPanel));
    await press("Download certificate data (JSON) for terms.pdf, sent to Ana");
    expect(saved.saveText).toHaveBeenCalledWith('{"request_id":"r1"}', "certificate-r1.json", "application/json;charset=utf-8");
  });
});

describe("the log of a campaign that was already there", () => {
  it("does not say it was created", async () => {
    calls.ads.mockResolvedValue({ plan: PLAN, daily: false, currency: "USD", writes: [{ kind: "CREATE_CAMPAIGN", object_id: "c9", before: "", after: "PAUSED cap 5000", outcome: "ALREADY", detail: "", at: "2026-12-31T00:00:00Z" }] });
    await show(createElement(AdsSection, { canRun: true, canWrite: true }));
    expect(document.body.textContent).toContain("Campaign c9 was already there.");
    expect(document.body.textContent).not.toContain("Created campaign c9");
  });
});
