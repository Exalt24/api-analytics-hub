// @vitest-environment jsdom
/**
 * What somebody using the product every day ran into: a change beside a figure it was not of, an unfinished month that did not say so, order values missing from the day
 * table, ninety days with no comparison and no reason, no month view, no way to take a signing request back or read its file, and no screen for keys, stores, clients or the
 * monthly email. The server is a stand-in.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import Dashboard from "@/app/page";
import { AccessPanel } from "@/components/AccessPanel";
import { MonthlyEmail } from "@/components/MonthlyEmail";
import { SigningPanel } from "@/components/SigningPanel";
import { signInNext, signingDates } from "@/lib/esign";
import { ApiError, type KpiPoint } from "@/lib/api";
import { byDay, changeText, compareMonth, monthDays } from "@/lib/kpis";
import { buildCsv } from "@/lib/report/csv";
import { compareMonths, unfinishedMonth, type DailyRow } from "@/lib/report/data";
import { buildPdf } from "@/lib/report/pdf";
import { buildXlsx } from "@/lib/report/xlsx";
import { readCsv, readPdf, readXlsx } from "./readback";
import { sampleData } from "./report-data";

const server = vi.hoisted(() => ({
  me: vi.fn(), kpis: vi.fn(), connections: vi.fn(), runs: vi.fn(), signing: vi.fn(), signingDocument: vi.fn(), withdrawSigning: vi.fn(),
  access: vi.fn(), createKey: vi.fn(), revokeKey: vi.fn(), connectStore: vi.fn(), addClient: vi.fn(), mailSchedule: vi.fn(), saveMailSchedule: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...server } };
});
vi.mock("next/link", () => ({ default: (props: React.AnchorHTMLAttributes<HTMLAnchorElement>) => <a {...props} /> }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;
const saved: string[] = [];

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  for (const mock of Object.values(server)) mock.mockReset();
  server.me.mockResolvedValue({ role: "admin", account: "Alpha Outfitters", slug: "alpha" });
  server.connections.mockResolvedValue({ connections: [] });
  server.runs.mockResolvedValue({ runs: [] });
  server.mailSchedule.mockResolvedValue({ available: true, mail_set: true, schedule: null, last_sent: null });
  saved.length = 0;
  URL.createObjectURL = () => "blob:x";
  URL.revokeObjectURL = () => undefined;
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
    saved.push(this.download);
  });
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.restoreAllMocks();
});

const mount = async (node: React.ReactNode) => {
  await act(async () => root.render(node));
  await act(async () => undefined);
};
const named = (name: string) => [...host.querySelectorAll("button")].find((b) => (b.getAttribute("aria-label") ?? b.textContent) === name || b.textContent === name);
const press = async (name: string) => {
  expect(named(name), name).toBeDefined();
  await act(async () => named(name)?.click());
};
const put = async (selector: string, value: string) =>
  act(async () => {
    const field = host.querySelector<HTMLInputElement>(selector);
    expect(field, selector).not.toBeNull();
    const proto = field instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, "value")?.set?.call(field, value);
    field?.dispatchEvent(new Event(field instanceof HTMLSelectElement ? "change" : "input", { bubbles: true }));
  });

const point = (day: string, metric: string, value: number, currency: string | null = null): KpiPoint => ({ observed_on: day, metric_key: metric, value_numeric: value, currency });

describe("a change and the figure it is of", () => {
  it("says which days and which figure it is of when that is not the one on the card", () => {
    expect(changeText(547, 504, "1 to 29 November", { days: "1 to 29 December", text: "547" })).toBe("1 to 29 December: 547, up 9% on 1 to 29 November");
    expect(changeText(5, 5, 7, { days: "the last 7 full days", text: "5" })).toBe("The last 7 full days: 5, no change on the 7 days before");
    expect(changeText(5, 4, 7)).toBe("Up 25% on the 7 days before");
  });

  it("is written so on the dashboard, where the card holds today and the change does not", async () => {
    const today = "2026-12-30";
    const days = (from: number, count: number) => Array.from({ length: count }, (_, i) => new Date(Date.UTC(2026, 11, from + i)).toISOString().slice(0, 10));
    server.kpis.mockResolvedValue({
      window_days: 7, metrics: ["orders"], today, last_synced_at: null,
      points: days(24, 7).map((d) => point(d, "orders", 10)),
      earlier_points: days(16, 8).map((d) => point(d, "orders", 8)),
    });
    await mount(<Dashboard />);
    expect(host.textContent).toContain("The last 7 full days: 68, up 21% on the 7 days before");
  });

  it("is read again when the tab is come back to, and a failed reading leaves what is shown", async () => {
    const figures = (orders: number) => ({
      window_days: 7, metrics: ["orders"], today: "2026-12-30", last_synced_at: null,
      points: [point("2026-12-29", "orders", orders)], earlier_points: [],
    });
    let shown: "visible" | "hidden" = "hidden";
    vi.spyOn(document, "visibilityState", "get").mockImplementation(() => shown);
    const back = (as: "visible" | "hidden") =>
      act(async () => {
        shown = as;
        document.dispatchEvent(new Event("visibilitychange"));
      });
    server.kpis.mockResolvedValue(figures(133));
    await mount(<Dashboard />);
    server.kpis.mockResolvedValue(figures(140));
    await back("hidden");
    expect(server.kpis).toHaveBeenCalledTimes(1);
    await back("visible");
    expect(host.textContent).toContain("140");
    server.kpis.mockRejectedValue(new Error("offline"));
    await back("visible");
    expect(server.kpis).toHaveBeenCalledTimes(3);
    expect(host.textContent).toContain("140");
    expect(host.textContent).not.toContain("Could not reach the server");
  });

  it("names a store never read beside the totals that leave it out", async () => {
    const today = "2026-12-30";
    server.kpis.mockResolvedValue({
      window_days: 7, metrics: ["orders"], today, last_synced_at: null,
      points: [point("2026-12-29", "orders", 10)], earlier_points: [], unread_stores: ["Second shop", "Third shop"],
    });
    await mount(<Dashboard />);
    expect(host.textContent).toContain("Second shop and Third shop are connected but have not been read yet, so these figures do not include them.");
  });

  it("is not worked out across a store disconnected part way, and the page says why", async () => {
    const today = "2026-12-30";
    const days = (from: number, count: number) => Array.from({ length: count }, (_, i) => new Date(Date.UTC(2026, 11, from + i)).toISOString().slice(0, 10));
    server.kpis.mockResolvedValue({
      window_days: 7, metrics: ["orders"], today, last_synced_at: null,
      points: days(24, 7).map((d) => point(d, "orders", 10)),
      earlier_points: days(16, 8).map((d) => point(d, "orders", 18)),
      disconnected: [{ label: "Pop-up store", last: "2026-12-22" }],
    });
    await mount(<Dashboard />);
    expect(host.textContent).not.toMatch(/(Up|Down) \d+%/);
    expect(host.textContent).toContain("There is no change to show: the two periods do not hold the same stores.");
    expect(host.textContent).toContain("Pop-up store is disconnected, so its sales are here to 22 December 2026 only.");
  });

  it("is written so on the PDF of a month that is still running", async () => {
    const row = (date: string, value: bigint): DailyRow => ({ date, metricKey: "orders", label: "Orders", unit: "count", currency: null, value });
    const daily = [row("2026-12-01", 500n), row("2026-12-02", 47n), row("2026-12-03", 13n)];
    const comparison = compareMonths("2026-12", daily, [row("2026-11-01", 500n), row("2026-11-02", 4n)], "2026-12-03");
    expect(comparison?.days).toBe("1 to 2 December");
    const data = sampleData({ month: "2026-12", daily, totals: [{ metricKey: "orders", label: "Orders", unit: "count", currency: null, total: 560n, daysWithData: 3 }], comparison });
    const flat = (await readPdf(await buildPdf(data))).lines.join("\n");
    expect(flat).toMatch(/Orders 560 3 days, up 9% \(547\)/);
    expect(flat).toContain("It is the change for 1 to 2 December.");
  });
});

describe("a month that is not over", () => {
  const data = sampleData();

  it("is named as such, with today said when its figures are in", () => {
    expect(unfinishedMonth("2026-10", data.daily, "2026-10-03")).toEqual({ note: "1 to 3 October, today not complete", partialDay: "2026-10-03" });
    expect(unfinishedMonth("2026-10", data.daily, "2026-10-09")).toEqual({ note: "1 to 3 October, the month is not over" });
    expect(unfinishedMonth("2026-10", data.daily, "2026-11-01")).toBeUndefined();
  });

  it("says so in the CSV, the workbook and the PDF", async () => {
    const marked = sampleData({ unfinished: unfinishedMonth("2026-10", data.daily, "2026-10-03") });
    expect(readCsv(buildCsv(marked)).find((r) => r[0] === "note")?.[1]).toBe("1 to 3 October, today not complete");
    expect((await readXlsx(await buildXlsx(marked))).sheets.Summary).toContainEqual(["Month to date", "1 to 3 October, today not complete"]);
    expect((await readPdf(await buildPdf(marked))).text).toContain("Month to date: 1 to 3 October, today not complete.");
    expect((await readPdf(await buildPdf(data))).text).not.toContain("Month to date");
  });
});

describe("the PDF's day table", () => {
  it("never leaves the Total row alone on a page, whatever the month holds", async () => {
    for (let count = 20; count <= 31; count += 1) {
      for (const metrics of [1, 3]) {
        const daily = Array.from({ length: count }, (_, i) =>
          ["orders", "gross_sales", "refunds"].slice(0, metrics).map((key): DailyRow => ({ date: `2026-10-${String(i + 1).padStart(2, "0")}`, metricKey: key, label: key, unit: "count", currency: null, value: 1n })),
        ).flat();
        const totals = ["orders", "gross_sales", "refunds"].slice(0, metrics).map((key) => ({ metricKey: key, label: key, unit: "count" as const, currency: null, total: BigInt(count), daysWithData: count }));
        const pdf = await buildPdf(sampleData({ daily, totals }));
        const { getDocumentProxy, extractText } = await import("unpdf");
        const pages = (await extractText(await getDocumentProxy(new Uint8Array(pdf)), { mergePages: false })).text as unknown as string[];
        for (const page of pages) if (/\bTotal\b\s+\d/.test(page)) expect(page, `${count} days, ${metrics} figures`).toContain(`2026-10-${String(count).padStart(2, "0")}`);
      }
    }
  }, 60_000);
});

describe("the day table and the month view", () => {
  it("works a day's order value out from its gross sales and orders when the store keeps none", () => {
    const rows = byDay([point("2026-12-01", "gross_sales", 1000, "USD"), point("2026-12-01", "orders", 3), point("2026-12-02", "orders", 0), point("2026-12-02", "gross_sales", 0, "USD")]);
    const of = (day: string) => rows.find((r) => r.day === day)?.values.avg_order_value;
    expect(of("2026-12-01")).toEqual(point("2026-12-01", "avg_order_value", 333, "USD"));
    expect(of("2026-12-02")).toBeUndefined();
  });

  it("compares a running month over its full days against the same days of the month before", () => {
    const answer = compareMonth([point("2026-12-01", "orders", 4), point("2026-12-02", "orders", 9)], [point("2026-11-01", "orders", 2), point("2026-11-02", "orders", 9)], "2026-12", "2026-12-02");
    expect([answer?.through, answer?.current.orders?.value, answer?.previous.orders?.value]).toEqual([1, 4, 2]);
    expect(monthDays("2026-11", "2026-12-30")).toHaveLength(30);
    expect(monthDays("2026-12", "2026-12-02")).toEqual(["2026-12-01", "2026-12-02"]);
  });

  it("says why there is no change when the history is too short, and claims no earlier bars", async () => {
    server.kpis.mockResolvedValue({ window_days: 90, metrics: ["orders"], today: "2026-12-30", last_synced_at: null, points: [point("2026-12-29", "orders", 3), point("2026-12-30", "orders", 1)], earlier_points: [] });
    await mount(<Dashboard />);
    expect(host.textContent).toContain("Not enough history to compare 90 days with the 90 before them.");
    expect(host.textContent).toContain("No earlier figures are stored to show behind these.");
    expect(host.textContent).not.toContain("The pale bars");
  });

  it("says the month has no full day yet on its 1st, and does not blame the history", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2027-01-01T09:00:00Z"));
    const december = Array.from({ length: 31 }, (_, i) => point(`2026-12-${String(i + 1).padStart(2, "0")}`, "orders", 3));
    server.kpis.mockResolvedValue({ window_days: 30, metrics: ["orders"], today: "2027-01-01", last_synced_at: null, history_from: "2026-10-01", points: [point("2027-01-01", "orders", 1)], earlier_points: december });
    await mount(<Dashboard />);
    const select = [...host.querySelectorAll("label")].find((l) => l.textContent?.startsWith("Month"))?.querySelector("select");
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")?.set?.call(select, "2027-01");
      select?.dispatchEvent(new Event("change", { bubbles: true }));
    });
    await act(async () => undefined);
    expect(host.textContent).toContain("January 2027 has no full day yet, so there is no change to show against December 2026. Today is left out.");
    expect(host.textContent).not.toContain("Not enough history");
    vi.useRealTimers();
  });

  it("asks for a calendar month when one is chosen", async () => {
    server.kpis.mockResolvedValue({ window_days: 30, metrics: ["orders"], today: "2026-12-30", last_synced_at: null, points: [point("2026-11-02", "orders", 3)], earlier_points: [point("2026-10-02", "orders", 2)] });
    await mount(<Dashboard />);
    const select = [...host.querySelectorAll("label")].find((l) => l.textContent?.startsWith("Month"))?.querySelector("select");
    const month = [...(select?.options ?? [])].map((o) => o.value).filter(Boolean)[1] as string;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")?.set?.call(select, month);
      select?.dispatchEvent(new Event("change", { bubbles: true }));
    });
    expect(server.kpis).toHaveBeenLastCalledWith(7, undefined, month);
    expect([...host.querySelectorAll('[aria-label="Date range"] button')].map((b) => b.getAttribute("aria-pressed"))).toEqual(["false", "false", "false"]);
  });
});

const REQUEST = { id: "r1", document_name: "Service agreement.pdf", signer_name: "Ana Reyes", signer_email: "ana@example.com", created_at: "2026-12-30T01:00:00Z", expires_at: "2027-01-02T01:00:00Z", client_link: null };

describe("signing", () => {
  it("says when a request was declined or withdrawn, and never that it still expires", () => {
    expect(signingDates({ ...REQUEST, status: "declined", declined_at: "2026-12-30T02:00:00Z" })).toMatch(/Declined 2026-12-30/);
    expect(signingDates({ ...REQUEST, status: "withdrawn", withdrawn_at: "2026-12-30T03:00:00Z" })).toMatch(/Withdrawn 2026-12-30/);
    expect(signingDates({ ...REQUEST, status: "declined" })).not.toMatch(/Due|Expire/);
  });

  it("sends a person on to the sign page they asked for, and nowhere else", () => {
    const id = "00000000-0000-4000-8000-000000000001";
    expect(signInNext(`/sign/${id}`)).toBe(`/sign/${id}`);
    for (const other of [`//evil.example/sign/${id}`, `/sign/${id}/submit`, "/sign/nope", "https://evil.example", null, undefined]) expect(signInNext(other)).toBeNull();
  });

  it("reads the two downloads of a signed request as two things, not one run together", async () => {
    server.signing.mockResolvedValue({ requests: [{ ...REQUEST, status: "signed", signed_at: "2026-12-30T02:00:00Z" }] });
    await mount(<SigningPanel />);
    expect(host.textContent).toContain("Download document Download certificate");
  });

  it("offers the file on every row and a two press withdrawal on a waiting one", async () => {
    server.signing.mockResolvedValue({ requests: [{ ...REQUEST, status: "pending" }, { ...REQUEST, id: "r2", document_name: "Old.pdf", status: "declined", declined_at: "2026-12-30T02:00:00Z" }] });
    server.signingDocument.mockResolvedValue(new Blob(["pdf"]));
    server.withdrawSigning.mockResolvedValue({ status: "withdrawn" });
    await mount(<SigningPanel />);
    await press("Download document Old.pdf, sent to Ana Reyes");
    expect(server.signingDocument).toHaveBeenCalledWith("r2");
    expect(saved).toEqual(["Old.pdf"]);
    expect([...host.querySelectorAll("summary")].map((s) => s.getAttribute("aria-label"))).toEqual(["Withdraw request for Service agreement.pdf, sent to Ana Reyes"]);
    expect(server.withdrawSigning).not.toHaveBeenCalled();
    await press("Yes, withdraw it: Service agreement.pdf, sent to Ana Reyes");
    expect(server.withdrawSigning).toHaveBeenCalledWith("r1");
  });
});

const ACCESS = {
  portal_url: "https://alpha.portal.example/",
  can_connect_store: true,
  can_add_client: true,
  keys: [
    { id: "k1", label: "owner", role: "admin", created_at: "2026-12-01T00:00:00Z", revoked_at: null, current: true },
    { id: "k2", label: "Ana", role: "viewer", created_at: "2026-12-02T00:00:00Z", revoked_at: null, current: false },
  ],
};

describe("clients and access", () => {
  it("makes a key that is shown once, revokes another in two presses, connects a store and adds a client", async () => {
    server.access.mockResolvedValue(ACCESS);
    server.createKey.mockResolvedValue({ key: "aah_new_viewer_key", label: "Ben", role: "viewer" });
    server.revokeKey.mockResolvedValue({ revoked: true });
    server.connectStore.mockResolvedValue({ shop: "ana.myshopify.com" });
    server.addClient.mockResolvedValue({ name: "Bravo", slug: "bravo", key: "aah_bravo_admin_key", portal_url: null });
    await mount(<AccessPanel />);
    expect(host.textContent).toContain("https://alpha.portal.example/");
    await put('input[name="label"]', "Ben");
    await press("Make key");
    expect(server.createKey).toHaveBeenCalledWith("Ben", "viewer");
    expect(host.textContent).toContain("aah_new_viewer_key");
    // the key in use has no revoke
    expect([...host.querySelectorAll("summary")].map((s) => s.getAttribute("aria-label")).filter(Boolean)).toEqual([expect.stringMatching(/^Revoke the key of Ana, made /)]);
    await press("Yes, revoke it");
    expect(server.revokeKey).toHaveBeenCalledWith("k2");
    await put('input[name="shop"]', "ana.myshopify.com");
    await put('input[name="token"]', "shpat_token_123");
    await press("Connect store");
    expect(server.connectStore).toHaveBeenCalledWith("ana.myshopify.com", { access_token: "shpat_token_123" }, "");
    await put('input[name="client"]', "Bravo");
    await put('input[name="slug"]', "bravo");
    await put('input[name="agency"]', "the-agency-secret");
    await press("Add client");
    expect(server.addClient).toHaveBeenCalledWith("Bravo", "bravo", "the-agency-secret");
    expect(host.textContent).toContain("aah_bravo_admin_key");
  });

  it("keeps each accepted key so the next client is one choice away, and signing out keeps none", async () => {
    server.access.mockResolvedValue(ACCESS);
    server.me.mockImplementation(async () => {
      const bravo = window.localStorage.getItem("apiKey") === "aah_bravo_admin_key";
      return { role: "admin", account: bravo ? "Bravo" : "Alpha Outfitters", slug: bravo ? "bravo" : "alpha" };
    });
    await mount(<AccessPanel />);
    expect(host.querySelector(".keybar select")).toBeNull();
    await press("Add another key");
    await put('input[aria-label="API key"]', "aah_bravo_admin_key");
    await press("Use key");
    await act(async () => undefined);
    const options = () => [...host.querySelectorAll(".keybar option")].map((o) => o.textContent);
    expect(options()).toEqual(["Alpha Outfitters (admin)", "Bravo (admin)"]);
    await put(".keybar select", "aah_admin_key_1");
    expect(window.localStorage.getItem("apiKey")).toBe("aah_admin_key_1");
    await press("Sign out");
    expect([window.localStorage.getItem("apiKey"), window.localStorage.getItem("apiClients")]).toEqual([null, null]);
  });
});

describe("a change the server refuses", () => {
  const refused = (status: number, message: string) => new ApiError(status, message);
  const said = (box: string) => {
    const field = host.querySelector<HTMLInputElement>(`input[name="${box}"]`) as HTMLInputElement;
    expect(field.getAttribute("aria-invalid"), box).toBe("true");
    expect(document.activeElement, box).toBe(field);
    return host.querySelector(`#${field.getAttribute("aria-describedby")}`)?.textContent;
  };
  const alerts = () => [...host.querySelectorAll('[role="alert"]')].map((a) => a.textContent);

  it("is said under the box it is about, once, with no Try again", async () => {
    server.access.mockResolvedValue(ACCESS);
    server.connectStore.mockRejectedValueOnce(refused(409, "That store is already connected to this account."));
    server.connectStore.mockRejectedValueOnce(refused(422, "Give the store's myshopify.com address, like example.myshopify.com."));
    server.addClient.mockRejectedValueOnce(refused(403, "That agency key was not accepted."));
    server.addClient.mockRejectedValueOnce(refused(409, "That short name is already taken."));
    await mount(<AccessPanel />);
    await put('input[name="shop"]', "my-bike-shop");
    await put('input[name="token"]', "shpat_token_123");
    await press("Connect store");
    expect(said("shop")).toBe("That store is already connected to this account.");
    await press("Connect store");
    expect(said("shop")).toBe("Give the store's myshopify.com address, like example.myshopify.com.");
    expect(alerts()).toHaveLength(1);
    await put('input[name="client"]', "Bravo");
    await put('input[name="slug"]', "bravo");
    await put('input[name="agency"]', "the-wrong-secret");
    await press("Add client");
    expect(said("agency")).toBe("That agency key was not accepted.");
    await press("Add client");
    expect(said("slug")).toBe("That short name is already taken.");
    expect(named("Try again")).toBeUndefined();
  });

  it("that is about no box is said beside its own form and brought into view", async () => {
    server.access.mockResolvedValue(ACCESS);
    server.connectStore.mockRejectedValue(refused(409, "This server has no usable credential key, so it cannot keep a store's token. Nothing was saved."));
    const shown: Element[] = [];
    Element.prototype.scrollIntoView = function () {
      shown.push(this);
    };
    try {
      await mount(<AccessPanel />);
      await put('input[name="shop"]', "ana.myshopify.com");
      await put('input[name="token"]', "shpat_token_123");
      await press("Connect store");
      const box = host.querySelector(".error") as HTMLElement;
      expect(box.closest("section")?.getAttribute("aria-labelledby")).toBe("store-heading");
      expect(box.textContent).toBe("This server has no usable credential key, so it cannot keep a store's token. Nothing was saved.");
      expect(shown).toContain(box);
    } finally {
      delete (Element.prototype as Partial<Element>).scrollIntoView;
    }
  });
});

describe("a key that is shown once", () => {
  const key = (id: string, revoked_at: string | null) => ({ id, label: "Ben", role: "viewer", created_at: "2026-12-30T00:00:00Z", revoked_at, current: false });
  const listed = (...keys: ReturnType<typeof key>[]) => ({ ...ACCESS, keys: [ACCESS.keys[0], key("k0", "2026-12-01T00:00:00Z"), ...keys] });

  it("is brought to the person, and is taken off the page once it is revoked", async () => {
    server.access.mockResolvedValueOnce(listed()).mockResolvedValueOnce(listed(key("k3", null))).mockResolvedValue(listed(key("k3", "2026-12-30T01:00:00Z")));
    server.createKey.mockResolvedValue({ key: "aah_new_viewer_key", label: "Ben", role: "viewer" });
    server.revokeKey.mockResolvedValue({ revoked: true });
    await mount(<AccessPanel />);
    await put('input[name="label"]', "Ben");
    await press("Make key");
    // an older revoked key of the same name does not hide the new one
    expect(host.textContent).toContain("aah_new_viewer_key");
    // the focus is on its Copy button, which also scrolls it into view on a phone
    expect(document.activeElement).toBe(host.querySelector(".ok-note button"));
    await press("Yes, revoke it");
    expect(server.revokeKey).toHaveBeenCalledWith("k3");
    expect(host.textContent).not.toContain("aah_new_viewer_key");
  });
});

describe("the monthly email", () => {
  it("marks, focuses and describes the box of a refused address", async () => {
    await mount(<MonthlyEmail apiKey="aah_admin_key_1" writer />);
    await press("Save email");
    const address = host.querySelector<HTMLInputElement>('input[name="email"]') as HTMLInputElement;
    expect(address.getAttribute("aria-invalid")).toBe("true");
    expect(host.querySelector(`#${address.getAttribute("aria-describedby")}`)?.textContent).toBe("Type one email address.");
    expect(document.activeElement).toBe(address);
    expect(server.saveMailSchedule).not.toHaveBeenCalled();
  });

  it("is saved with its address and day", async () => {
    // the backend answers with the setting it stored, without what the page had shown
    server.saveMailSchedule.mockImplementation(async ({ email, day_of_month, enabled }) => ({ email, day_of_month, enabled }));
    await mount(<MonthlyEmail apiKey="aah_admin_key_1" writer />);
    await put('input[name="email"]', "owner@example.com");
    await put('select[name="day"]', "5");
    await press("Save email");
    expect(server.saveMailSchedule).toHaveBeenCalledWith({ email: "owner@example.com", day_of_month: 5, enabled: true, seen: null });
    expect(host.textContent).toContain("Saved. Each month's report goes to owner@example.com.");
    // the next save is made against what was just saved
    await put('select[name="day"]', "9");
    await press("Save email");
    expect(server.saveMailSchedule).toHaveBeenLastCalledWith({ email: "owner@example.com", day_of_month: 9, enabled: true, seen: { email: "owner@example.com", day_of_month: 5, enabled: true } });
  });

  it("refused because another page saved first, reads what is stored now", async () => {
    server.saveMailSchedule.mockRejectedValue(new ApiError(409, "The monthly email was changed since this page was read, so nothing was saved. It is shown as it is now."));
    await mount(<MonthlyEmail apiKey="aah_admin_key_1" writer />);
    server.mailSchedule.mockResolvedValue({ available: true, mail_set: true, schedule: { email: "other@example.com", day_of_month: 3, enabled: true }, last_sent: null });
    await put('input[name="email"]', "owner@example.com");
    await press("Save email");
    expect(host.textContent).toContain("changed since this page was read");
    expect(host.querySelector<HTMLInputElement>('input[name="email"]')?.value).toBe("other@example.com");
  });

  it("says when the server cannot send, and offers nothing on a server without the table", async () => {
    server.mailSchedule.mockResolvedValue({ available: true, mail_set: false, schedule: null, last_sent: null });
    await mount(<MonthlyEmail apiKey="aah_admin_key_1" writer />);
    expect(host.textContent).toContain("This server cannot send mail yet.");
    server.mailSchedule.mockResolvedValue({ available: false, mail_set: false, schedule: null, last_sent: null });
    await mount(<MonthlyEmail apiKey="aah_admin_key_2" writer />);
    expect(host.textContent).toBe("");
  });
});
