// @vitest-environment jsdom
/**
 * Every "Try again" in the app: the keyboard stays on the button while the read runs and when it fails again, and the second failure is said.
 * An alert that already holds the sentence does not change, so without that a retry that failed cannot be told from one still loading.
 *
 * The last test reads the sources, so a new "Try again" fails here until it is added to the list above it.
 */
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { act, type ReactElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import Page from "@/app/page";
import { AccessPanel } from "@/components/AccessPanel";
import { DeliveriesPanel } from "@/components/DeliveriesPanel";
import { InventoryPanel } from "@/components/InventoryPanel";
import { MonthlyEmail } from "@/components/MonthlyEmail";
import { FirstReads, useFound, useLoaded } from "@/components/operations/shared";
import { PlatformSection } from "@/components/PlatformSection";
import { PublishPanel } from "@/components/PublishPanel";
import { PurchaseOrders } from "@/components/PurchaseOrders";
import { SearchPanel } from "@/components/SearchPanel";
import { SigningPanel } from "@/components/SigningPanel";
import { StockSetup } from "@/components/StockSetup";
import { TextingPanel } from "@/components/TextingPanel";
import { ApiError } from "@/lib/api";

const server = vi.hoisted(() => ({
  me: vi.fn(), kpis: vi.fn(), connections: vi.fn(), runs: vi.fn(), signing: vi.fn(), texting: vi.fn(), social: vi.fn(), access: vi.fn(), platforms: vi.fn(),
  mailSchedule: vi.fn(), searchQueries: vi.fn(), storeDeliveries: vi.fn(), stockSetup: vi.fn(),
}));
const actions = vi.hoisted(() => ({ loadPlanAction: vi.fn(), loadOrdersAction: vi.fn(), accountAction: vi.fn(), recalculatePlanAction: vi.fn() }));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...server } };
});
vi.mock("@/app/inventory/actions", () => actions);
vi.mock("@/app/account-actions", () => ({ accountAction: actions.accountAction }));
vi.mock("next/link", () => ({ default: (props: React.AnchorHTMLAttributes<HTMLAnchorElement>) => <a {...props} /> }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;
const DOWN = new ApiError(503, "The server is restarting.");
const KPIS = { window_days: 7, metrics: [], points: [], last_synced_at: null };

beforeEach(() => {
  vi.useFakeTimers();
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  for (const mock of [...Object.values(server), ...Object.values(actions)]) mock.mockReset();
  // every read a page makes beside the one under test answers with nothing
  for (const mock of Object.values(server)) mock.mockResolvedValue({});
  server.me.mockResolvedValue({ role: "admin", account: "Alpha Outfitters", slug: "alpha" });
  server.kpis.mockResolvedValue(KPIS);
  server.connections.mockResolvedValue({ connections: [] });
  server.runs.mockResolvedValue({ runs: [] });
  server.platforms.mockResolvedValue({ platforms: [] });
  server.searchQueries.mockResolvedValue({ days: 30, top: [], like: null });
  server.storeDeliveries.mockResolvedValue({ deliveries: [] });
  server.stockSetup.mockResolvedValue({ suppliers: [], products: [] });
  actions.accountAction.mockResolvedValue({ state: "ok", role: "admin" });
  actions.loadOrdersAction.mockResolvedValue({ ok: true, orders: [] });
  vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new Error("no server here")));
  window.scrollBy = vi.fn() as unknown as typeof window.scrollBy;
  Element.prototype.scrollIntoView = () => undefined;
  const announcer = document.createElement("div");
  announcer.id = "announcer";
  host = document.createElement("div");
  document.body.append(announcer, host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  document.getElementById("announcer")?.remove();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

const settle = async () => {
  for (let i = 0; i < 4; i++) await act(async () => void (await vi.advanceTimersByTimeAsync(20)));
};
const mount = async (node: ReactElement) => {
  await act(async () => root.render(node));
  await settle();
};
const said = () => document.getElementById("announcer")?.textContent ?? "";
const button = (name: string) => [...host.querySelectorAll("button")].find((b) => (b.getAttribute("aria-label") ?? b.textContent) === name) as HTMLButtonElement | undefined;

/** A read that fails at once until `hold` is called, then waits to be told to fail. */
function failing(mock: ReturnType<typeof vi.fn>, error: unknown = DOWN) {
  mock.mockRejectedValue(error);
  let fail: () => void = () => undefined;
  return {
    hold: () => mock.mockImplementation(() => new Promise((_, reject) => (fail = () => reject(error)))),
    fail: () => act(async () => fail()),
  };
}

/** Press it, and hold the read open: the button stays with the keyboard on it, then and after the read fails again, and that is said. */
async function pressAndFailAgain(name: string, read: ReturnType<typeof failing>, words: string) {
  const retry = button(name);
  expect(retry, `no "${name}" button: ${host.textContent}`).toBeDefined();
  read.hold();
  await act(async () => {
    retry?.focus();
    retry?.click();
  });
  await settle();
  expect(button(name), "the button left the page while the read ran").toBe(retry);
  expect(document.activeElement).toBe(retry);
  document.getElementById("announcer")!.textContent = "";
  await read.fail();
  await settle();
  expect(button(name)).toBe(retry);
  expect(document.activeElement).toBe(retry);
  expect(said()).toContain(words);
}

const UNREAD = "error 503";

/** A section as the operations page draws one, over the shared loader. */
function Section({ read }: { read: () => Promise<{ waiting: number }> }) {
  const { data } = useLoaded(read);
  return <p>{data?.waiting}</p>;
}

function Found({ read }: { read: (find?: string) => Promise<{ waiting: number }> }) {
  const { error, look } = useFound(read);
  return (
    <>
      <button type="button" onClick={() => look("ana")}>
        Find
      </button>
      <p>{error}</p>
    </>
  );
}

/** The files with a "Try again" button, and what holds each one here. */
const COVERED = [
  "app/page.tsx",
  "components/AccessPanel.tsx",
  "components/InventoryPanel.tsx",
  "components/MonthlyEmail.tsx",
  "components/PlatformSection.tsx",
  "components/PublishPanel.tsx",
  "components/PurchaseOrders.tsx",
  "components/SigningPanel.tsx",
  "components/TextingPanel.tsx",
  "components/operations/shared.tsx",
];
/** These are not a read asked again in place: the whole page is replaced (and its alert is new), or the press is a change that says its own answer. */
const EXEMPT = ["app/error.tsx", "components/operations/ShipmentsSection.tsx"];

describe("a Try again that fails again", () => {
  it("dashboard figures", async () => {
    const read = failing(server.kpis);
    await mount(<Page />);
    await pressAndFailAgain("Try again", read, UNREAD);
  });

  it("dashboard connection list", async () => {
    const read = failing(server.connections);
    await mount(<Page />);
    expect(said()).toContain("The connection list could not be loaded.");
    await pressAndFailAgain("Try again", read, "The connection list could not be loaded.");
  });

  it("dashboard sync log", async () => {
    const read = failing(server.runs);
    await mount(<Page />);
    await pressAndFailAgain("Try again to load the sync log", read, "The sync log could not be loaded.");
  });

  it("signing requests", async () => {
    const read = failing(server.signing);
    await mount(<SigningPanel />);
    await pressAndFailAgain("Try again", read, UNREAD);
  });

  it("texting", async () => {
    const read = failing(server.texting);
    await mount(<TextingPanel />);
    await pressAndFailAgain("Try again", read, UNREAD);
  });

  it("publishing", async () => {
    const read = failing(server.social);
    await mount(<PublishPanel />);
    await pressAndFailAgain("Try again", read, UNREAD);
  });

  it("a section of the operations page", async () => {
    const mock = vi.fn();
    const read = failing(mock);
    await mount(
      <FirstReads>
        <Section read={mock} />
      </FirstReads>,
    );
    await pressAndFailAgain("Try again", read, UNREAD);
  });

  it("access", async () => {
    const read = failing(server.access);
    await mount(<AccessPanel />);
    await pressAndFailAgain("Try again", read, UNREAD);
  });

  it("the platform list on Access", async () => {
    const read = failing(server.platforms);
    await mount(<PlatformSection connections={[]} canKeep onChanged={async () => undefined} />);
    await pressAndFailAgain("Try again to load the platforms", read, "The server could not answer (error 503). Try again in a moment.");
  });

  it("monthly email", async () => {
    const read = failing(server.mailSchedule);
    await mount(<MonthlyEmail apiKey="aah_admin_key_1" writer />);
    expect(said()).toBe("The monthly email could not be loaded.");
    await pressAndFailAgain("Try again to load the monthly email", read, "The monthly email could not be loaded.");
  });

  it("the suppliers on Inventory", async () => {
    const read = failing(server.stockSetup);
    await mount(<StockSetup changed={() => undefined} />);
    await pressAndFailAgain("Try again to load the suppliers", read, "The server could not answer (error 503). Try again in a moment.");
  });

  it("the stock plan", async () => {
    const read = failing(actions.loadPlanAction, new Error("down"));
    await mount(<InventoryPanel />);
    await pressAndFailAgain("Try again", read, "Could not reach the server. Try again.");
  });

  it("purchase orders", async () => {
    const read = failing(actions.loadOrdersAction, new Error("down"));
    const setError = vi.fn();
    await mount(<PurchaseOrders apiKey="aah_admin_key_1" ready writer reloadToken={0} setError={setError} setNotice={vi.fn()} onOrders={vi.fn()} onChanged={vi.fn()} onExport={vi.fn()} />);
    const retry = button("Try again to load the purchase orders")!;
    read.hold();
    await act(async () => {
      retry.focus();
      retry.click();
    });
    await read.fail();
    await settle();
    expect(document.activeElement).toBe(retry);
    // the page's alert is taken down and written again, so it is new to the screen reader
    expect(setError.mock.calls.slice(-2)).toEqual([[undefined], ["Could not reach the server. Try again.", true]]);
  });

  it("covers every file that draws one", () => {
    const drawn = ["app", "components"].flatMap((top) =>
      (readdirSync(top, { recursive: true }) as string[])
        .filter((name) => name.endsWith(".tsx"))
        .map((name) => join(top, name).replace(/\\/g, "/"))
        // a file draws one itself or uses the shared button, which is not a screen of its own
        .filter((path) => path !== "components/TryAgain.tsx" && />\s*Try again\s*<\/button>|<TryAgain /.test(readFileSync(path, "utf-8"))),
    );
    expect(drawn.sort()).toEqual([...COVERED, ...EXEMPT].sort());
  });
});

describe("a press with no Try again that fails a second time", () => {
  async function twice(press: () => void, fail: () => void) {
    fail();
    await act(async () => press());
    await settle();
    document.getElementById("announcer")!.textContent = "";
    await act(async () => press());
    await settle();
    expect(said()).toContain(UNREAD);
  }

  it("Find under Search queries", async () => {
    server.searchQueries.mockResolvedValue({ days: 30, top: [{ query: "mug", clicks: 1, impressions: 2, position: 3 }], like: null });
    await mount(<SearchPanel />);
    const box = host.querySelector<HTMLInputElement>('input[name="like"]')!;
    box.value = "cup";
    await twice(
      () => box.form?.requestSubmit(),
      () => server.searchQueries.mockRejectedValue(DOWN),
    );
  });

  it("Check again under Store messages", async () => {
    server.storeDeliveries.mockResolvedValue({ deliveries: [{ received_at: "2026-12-30T01:00:00Z", topic: "orders/paid", order_id: "1", conversion: null, conversion_note: null, store: "a" }] });
    await mount(<DeliveriesPanel />);
    await twice(
      () => button("Check again")?.click(),
      () => server.storeDeliveries.mockRejectedValue(DOWN),
    );
  });

  it("Find on a list already on screen", async () => {
    const read = vi.fn().mockResolvedValue({ waiting: 1 });
    await mount(<Found read={read} />);
    await twice(
      () => button("Find")?.click(),
      () => read.mockRejectedValue(DOWN),
    );
  });
});

describe("a page that reads by itself", () => {
  it("does not repeat the same failure aloud at every poll", async () => {
    const texting = { can_send: true, brands: [], campaigns: [], numbers: [], opt_ins: 0, opt_outs: 0, consents: [], inbound: [], messages: [{ key: "k1", from_number: "+1", to_number: "+2", body: "hi", state: "queued", detail: "", segments: 1, created_at: "2026-12-30T01:00:00Z" }] };
    server.texting.mockResolvedValueOnce(texting).mockRejectedValue(DOWN);
    await mount(<TextingPanel />);
    await act(async () => void (await vi.advanceTimersByTimeAsync(5000)));
    document.getElementById("announcer")!.textContent = "";
    await act(async () => void (await vi.advanceTimersByTimeAsync(10_000)));
    await settle();
    expect(said()).not.toContain(UNREAD);
  });
});

describe("a button above which the answer is written", () => {
  it("is held where it was, so a short window does not lose it", async () => {
    const plan = { tenantName: "Alpha", asOf: "2026-12-30", summary: { variants: 0, shortages: 0, toReorder: 0, bestSellers: 0, rising: 0, slowMovers: 0 }, lines: [], alerts: [], orders: [], promos: [] };
    actions.loadPlanAction.mockResolvedValue({ ok: true, plan });
    actions.recalculatePlanAction.mockResolvedValue({ ok: true, asOf: "2026-12-31" });
    await mount(<InventoryPanel />);
    const press = button("Recalculate plan")!;
    // where it is when pressed, and where the notice has pushed it
    press.getBoundingClientRect = () => ({ top: host.textContent?.includes("Plan recalculated for") ? 398 : 340 }) as DOMRect;
    await act(async () => {
      press.focus();
      press.click();
    });
    await settle();
    expect(window.scrollBy).toHaveBeenCalledWith(0, 58);
  });
});
