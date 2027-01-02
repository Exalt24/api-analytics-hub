// @vitest-environment jsdom
/** The thirteenth live review: the deck is opened from the page, a test email says it is being sent, and a name typed into the number search says so. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MonthlyEmail } from "@/components/MonthlyEmail";
import { TextingPanel } from "@/components/TextingPanel";
import { ApiError } from "@/lib/api";

const server = vi.hoisted(() => ({ me: vi.fn(), texting: vi.fn(), mailSchedule: vi.fn(), testMail: vi.fn(), downloadDeck: vi.fn() }));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...server } };
});
const saved = vi.hoisted(() => ({ saveBlob: vi.fn() }));
vi.mock("@/lib/report/download", async (original) => ({ ...(await original<typeof import("@/lib/report/download")>()), ...saved }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;
const schedule = { available: true, mail_set: true, schedule: { email: "owner@example.com", day_of_month: 3, enabled: true }, last_sent: null };

beforeEach(() => {
  window.localStorage.clear();
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  for (const mock of [...Object.values(server), saved.saveBlob]) mock.mockReset();
  server.me.mockResolvedValue({ role: "operator", account: "Alpha Outfitters", slug: "alpha" });
  server.mailSchedule.mockResolvedValue(schedule);
  server.texting.mockResolvedValue({ can_send: true, brands: [], campaigns: [], numbers: [{ number: "+15550000001", campaign_id: "visits" }], opt_ins: 0, opt_outs: 0, consents: [], messages: [], inbound: [] });
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  document.getElementById("announcer")?.remove();
});

const settle = async () => act(async () => new Promise((done) => setTimeout(done, 90)));
const mount = async (node: React.ReactNode) => {
  await act(async () => root.render(node));
  await settle();
};
const press = async (name: RegExp) => {
  const control = [...host.querySelectorAll("button")].find((c) => name.test(c.textContent ?? ""));
  expect(control, String(name)).toBeDefined();
  await act(async () => control!.click());
  await settle();
};

describe("the monthly deck", () => {
  it("is downloaded, and each of two stores has its own", async () => {
    const file = new Blob(["deck"]);
    server.downloadDeck.mockResolvedValue(file);
    await mount(<MonthlyEmail apiKey="aah_admin_key_1" writer />);
    await press(/^Download the deck for /);
    expect(server.downloadDeck).toHaveBeenLastCalledWith(expect.stringMatching(/^\d{4}-\d{2}$/), undefined);
    expect(saved.saveBlob).toHaveBeenLastCalledWith(file, expect.stringMatching(/^monthly_report_\d{4}-\d{2}\.pptx$/));
    expect(host.textContent).toContain("is downloaded.");

    server.mailSchedule.mockResolvedValue({ ...schedule, stores: 2, decks: [{ connection_id: "a", name: "Big Store" }, { connection_id: "b", name: "Small Store" }] });
    await mount(<MonthlyEmail apiKey="aah_admin_key_2" writer />);
    await press(/deck for Big Store$/);
    expect(server.downloadDeck).toHaveBeenLastCalledWith(expect.any(String), "a");
    expect(saved.saveBlob).toHaveBeenLastCalledWith(file, expect.stringMatching(/_Big_Store\.pptx$/));
    expect(host.textContent).toContain("The Big Store deck for ");
  });

  it("is not offered to a reader before anything was sent, and a refusal is shown", async () => {
    await mount(<MonthlyEmail apiKey="aah_admin_key_1" writer={false} />);
    expect(host.textContent).not.toContain("Download the deck");
    server.downloadDeck.mockRejectedValue(new ApiError(422, "Name the store the report is for."));
    await mount(<MonthlyEmail apiKey="aah_admin_key_1" writer />);
    await press(/^Download the deck for /);
    expect(host.textContent).toContain("Name the store the report is for.");
  });

  it("answers a press for the second store's deck while the first is on its way", async () => {
    server.downloadDeck.mockReturnValue(new Promise(() => undefined));
    server.mailSchedule.mockResolvedValue({ ...schedule, stores: 2, decks: [{ connection_id: "a", name: "Big Store" }, { connection_id: "b", name: "Small Store" }] });
    await mount(<MonthlyEmail apiKey="aah_admin_key_1" writer />);
    await press(/deck for Big Store$/);
    expect(host.textContent).toContain("Getting the Big Store deck");
    await press(/deck for Big Store$/);
    expect(host.textContent).not.toContain("was not taken");
    await press(/deck for Small Store$/);
    expect(host.textContent).toContain("That press was not taken");
    expect(server.downloadDeck).toHaveBeenCalledTimes(1);
  });

  it("says that an account with no store is sent nothing", async () => {
    server.mailSchedule.mockResolvedValue({ ...schedule, stores: 0, decks: [] });
    await mount(<MonthlyEmail apiKey="aah_admin_key_1" writer />);
    expect(host.textContent).toContain("none is connected, so a month with no saved sales is not sent until one is.");
    expect(host.textContent).not.toContain("daily run");
    expect(host.textContent).not.toContain("Next: ");
  });

  it("offers the corrected deck once a month that went out short has been read", async () => {
    server.downloadDeck.mockResolvedValue(new Blob(["deck"]));
    server.mailSchedule.mockResolvedValue({ ...schedule, stores: 1, stale_month: "2026-01", problem: "The January 2026 report went out before everything was read, so the copy sent is short." });
    await mount(<MonthlyEmail apiKey="aah_admin_key_1" writer />);
    await press(/^Download the corrected deck for January 2026$/);
    expect(server.downloadDeck).toHaveBeenLastCalledWith("2026-01", undefined, true);
    await press(/^Download the deck for /);
    expect(server.downloadDeck).toHaveBeenLastCalledWith(expect.not.stringMatching("2026-01"), undefined);
  });

  it("says a test is being sent, not saved", async () => {
    server.testMail.mockReturnValue(new Promise(() => undefined));
    await mount(<MonthlyEmail apiKey="aah_admin_key_1" writer />);
    await press(/^Send a test to /);
    expect(host.textContent).toContain("Sending the test");
    expect(host.textContent).not.toContain("Saving");
  });
});

describe("the number search", () => {
  it("says to type part of a number when a name is typed, and asks the server nothing", async () => {
    await mount(<TextingPanel />);
    const box = host.querySelector<HTMLInputElement>('[name="find"]') as HTMLInputElement;
    const asked = server.texting.mock.calls.length;
    box.value = "Maria";
    await act(async () => box.form!.requestSubmit());
    await settle();
    expect(host.textContent).toContain("Type part of a number to find it.");
    expect(server.texting.mock.calls.length).toBe(asked);
  });
});
