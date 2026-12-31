// @vitest-environment jsdom
/** The thirteenth live review: the deck is opened from the page, a test email says it is being sent, and a name typed into the number search says so. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MonthlyEmail } from "@/components/MonthlyEmail";
import { TextingPanel } from "@/components/TextingPanel";
import { ApiError } from "@/lib/api";

const server = vi.hoisted(() => ({ me: vi.fn(), texting: vi.fn(), mailSchedule: vi.fn(), testMail: vi.fn(), monthlyDeck: vi.fn(), buildDeck: vi.fn() }));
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
  it("is built when there is none yet and then downloaded", async () => {
    const file = new Blob(["deck"]);
    server.monthlyDeck.mockRejectedValueOnce(new ApiError(404, "no report has been built for that month")).mockResolvedValue(file);
    server.buildDeck.mockResolvedValue({ month: "x" });
    await mount(<MonthlyEmail apiKey="aah_admin_key_1" writer />);
    await press(/^Download the deck for /);
    expect(server.buildDeck).toHaveBeenCalledTimes(1);
    expect(saved.saveBlob).toHaveBeenCalledWith(file, expect.stringMatching(/^monthly_report_\d{4}-\d{2}\.pptx$/));
    expect(host.textContent).toContain("is downloaded.");
  });

  it("is not offered to a reader before anything was sent, and a refusal is shown", async () => {
    await mount(<MonthlyEmail apiKey="aah_admin_key_1" writer={false} />);
    expect(host.textContent).not.toContain("Download the deck");
    server.monthlyDeck.mockRejectedValue(new ApiError(422, "Name the store the report is for."));
    await mount(<MonthlyEmail apiKey="aah_admin_key_1" writer />);
    await press(/^Download the deck for /);
    expect(host.textContent).toContain("Name the store the report is for.");
    expect(server.buildDeck).not.toHaveBeenCalled();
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
