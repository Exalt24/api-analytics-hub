// @vitest-environment jsdom
/**
 * The keyboard review of 2026-12-31: a search that throws the page off its box, a new key drawn below the window, a saved promotion that jumps the
 * page, and an answer lying over its button. jsdom has no sizes, so the sizes are given here; e2e/after-a-press.spec.ts holds the same in a browser.
 */
import { readFileSync } from "node:fs";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AccessPanel } from "@/components/AccessPanel";
import { InventoryPanel } from "@/components/InventoryPanel";
import { PublishPanel } from "@/components/PublishPanel";
import { Said, type Change } from "@/components/operations/shared";
import { TextingPanel } from "@/components/TextingPanel";
import { holdPlace } from "@/lib/focus";

const server = vi.hoisted(() => ({ me: vi.fn(), texting: vi.fn(), access: vi.fn(), platforms: vi.fn(), createKey: vi.fn(), social: vi.fn() }));
const actions = vi.hoisted(() => ({ loadPlanAction: vi.fn(), loadOrdersAction: vi.fn(), accountAction: vi.fn(), addPromoAction: vi.fn(), removePromoAction: vi.fn() }));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...server } };
});
vi.mock("@/app/inventory/actions", () => actions);
vi.mock("@/app/account-actions", () => ({ accountAction: actions.accountAction }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;
/** What was asked to scroll into view, in order. */
let shown: Element[];

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  for (const mock of [...Object.values(server), ...Object.values(actions)]) mock.mockReset();
  server.me.mockResolvedValue({ role: "admin", account: "Alpha Outfitters", slug: "alpha" });
  server.platforms.mockResolvedValue({ platforms: [] });
  actions.accountAction.mockResolvedValue({ state: "ok", role: "admin" });
  actions.loadOrdersAction.mockResolvedValue({ ok: true, orders: [] });
  vi.stubGlobal("requestAnimationFrame", (run: () => void) => (run(), 0));
  window.scrollBy = vi.fn() as unknown as typeof window.scrollBy;
  shown = [];
  Element.prototype.scrollIntoView = function (this: Element) {
    shown.push(this);
  };
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const settle = async () => {
  for (let i = 0; i < 4; i++) await act(async () => undefined);
};
const mount = async (node: React.ReactNode) => {
  await act(async () => root.render(node));
  await settle();
};
const button = (name: string) => [...host.querySelectorAll("button")].find((b) => b.textContent === name) as HTMLButtonElement;
const at = (element: Element, ...boxes: { top: number; bottom: number }[]) => {
  let read = 0;
  element.getBoundingClientRect = () => boxes[Math.min(read++, boxes.length - 1)] as DOMRect;
};
const type = (input: HTMLInputElement, value: string) => {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set?.call(input, value);
  input.dispatchEvent(new Event("input", { bubbles: true }));
};

describe("finding a number", () => {
  it("holds the search box where it was while the lists above it change", async () => {
    server.texting.mockResolvedValue({ can_send: true, brands: [], campaigns: [], numbers: [], opt_ins: 0, opt_outs: 0, consents: [], messages: [], inbound: [] });
    await mount(<TextingPanel />);
    const box = host.querySelector<HTMLInputElement>('input[name="find"]') as HTMLInputElement;
    at(box, { top: 500, bottom: 530 }, { top: 300, bottom: 330 });
    await act(async () => {
      box.focus();
      type(box, "0141");
      box.form?.requestSubmit();
    });
    await settle();
    expect(window.scrollBy).toHaveBeenCalledWith(0, -200);
  });
});

describe("a redraw that lands after the press's work is over", () => {
  /** A form with its box focused, a box top that follows `top`, and what the press is to say. */
  const pressed = (top: { now: number }) => {
    host.innerHTML = '<form><input name="find"><p class="ok-note">Showing the newest.</p></form>';
    const box = host.querySelector("input") as HTMLInputElement;
    box.getBoundingClientRect = () => ({ top: top.now, bottom: top.now + 30 }) as DOMRect;
    box.focus();
    return holdPlace();
  };
  const redraw = async (words: string) => {
    (host.querySelector(".ok-note") as HTMLElement).textContent = words;
    await Promise.resolve();
  };

  it("still puts the box back where it was, once, and leaves the page alone after the answer", async () => {
    const top = { now: 340 };
    pressed(top)();
    expect(window.scrollBy).not.toHaveBeenCalled();
    top.now = -180;
    await redraw("Numbers found: 1.");
    expect(window.scrollBy).toHaveBeenCalledExactlyOnceWith(0, -520);
    top.now = 100;
    await redraw("Something else");
    expect(window.scrollBy).toHaveBeenCalledTimes(1);
  });

  it("is not moved again by a frame that comes after the answer, which would take back what uncovered it", async () => {
    let frame = () => {};
    vi.stubGlobal("requestAnimationFrame", (run: () => void) => ((frame = run), 0));
    const top = { now: 340 };
    pressed(top)();
    top.now = -180;
    await redraw("Numbers found: 1.");
    expect(window.scrollBy).toHaveBeenCalledTimes(1);
    top.now = 100;
    frame();
    expect(window.scrollBy).toHaveBeenCalledTimes(1);
  });

  it("is brought out from under an answer pinned over it", async () => {
    Object.defineProperty(window, "innerHeight", { value: 600, configurable: true });
    const settleNow = pressed({ now: 540 });
    at(host.querySelector(".ok-note") as Element, { top: 560, bottom: 600 });
    settleNow();
    expect(window.scrollBy).toHaveBeenCalledWith(0, 18);
  });

  it("is no longer watched once a second press has begun", async () => {
    const top = { now: 340 };
    pressed(top)();
    holdPlace();
    top.now = -180;
    await redraw("Numbers found: 1.");
    expect(window.scrollBy).not.toHaveBeenCalled();
  });
});

describe("a new key", () => {
  it("is brought back into view once the list it joins has been read again", async () => {
    const key = { id: "1", label: "Me", role: "admin", created_at: "2026-12-01T10:00:00Z", revoked_at: null, current: true };
    const list = (keys: unknown[]) => ({ portal_url: null, can_connect_store: false, can_add_client: false, keys, stores: [], connections: [] });
    let answer = (_: unknown) => {};
    server.access.mockResolvedValueOnce(list([key])).mockImplementation(() => new Promise((done) => (answer = done)));
    server.createKey.mockResolvedValue({ key: "aah_shown_once", label: "Sam", role: "viewer" });
    await mount(<AccessPanel />);
    const name = host.querySelector<HTMLInputElement>('input[name="label"]') as HTMLInputElement;
    await act(async () => {
      type(name, "Sam");
      name.focus();
      name.form?.requestSubmit();
    });
    await settle();
    const copy = document.activeElement as HTMLElement;
    expect(copy.closest(".ok-note")?.textContent).toContain("Key for Sam.");
    shown = [];
    await act(async () => answer(list([key, { ...key, id: "2", label: "Sam", current: false }])));
    await settle();
    expect(shown).toContain(copy.closest(".ok-note"));
  });
});

describe("a saved promotion", () => {
  it("is said by the notice without scrolling the page to it", async () => {
    actions.loadPlanAction.mockResolvedValue({
      ok: true,
      plan: { tenantName: "Alpha", asOf: "2026-12-30", summary: { variants: 0, shortages: 0, toReorder: 0, bestSellers: 0, rising: 0, slowMovers: 0 }, lines: [], alerts: [], orders: [], promos: [] },
    });
    actions.addPromoAction.mockResolvedValue({ ok: true, promoId: "p1" });
    await mount(<InventoryPanel />);
    const focused: [Element, FocusOptions | undefined][] = [];
    const real = HTMLElement.prototype.focus;
    vi.spyOn(HTMLElement.prototype, "focus").mockImplementation(function (this: HTMLElement, options?: FocusOptions) {
      focused.push([this, options]);
      real.call(this, options);
    });
    await act(async () => {
      type(host.querySelector('input[name="startsOn"]') as HTMLInputElement, "2031-03-01");
      type(host.querySelector('input[name="endsOn"]') as HTMLInputElement, "2031-03-03");
    });
    await act(async () => button("Save promotion").click());
    await settle();
    const notice = focused.filter(([element]) => element.textContent?.startsWith("Promotion saved."));
    expect(notice.map(([, options]) => options)).toEqual([{ preventScroll: true }]);
  });
});

describe("an answer beside what was pressed", () => {
  const change: Change = { doing: "", error: null, done: "", run: async () => true, quiet: () => {} };

  it("does not raise an old read failure while a press is under way", async () => {
    await mount(<Said change={{ ...change, doing: "Removing the row" }} loadError="Could not reach the server." />);
    expect(host.querySelector('[role="alert"]')).toBeNull();
    await mount(<Said change={change} loadError="Could not reach the server." />);
    expect(host.querySelector('[role="alert"]')?.textContent).toBe("Could not reach the server.");
  });

  async function answered(over: { top: number; bottom: number }, pressedInside: boolean) {
    Object.defineProperty(window, "innerHeight", { value: 400, configurable: true });
    const draw = (done: string) => (
      <>
        <button type="button">Elsewhere</button>
        <div>
          <button type="button">Read</button>
          <Said change={{ ...change, done }} />
        </div>
      </>
    );
    // the box is there from the first answer; the second one is measured
    await mount(draw("One."));
    const pressed = button(pressedInside ? "Read" : "Elsewhere");
    pressed.focus();
    at(pressed, { top: 300, bottom: 330 });
    at(host.querySelector(".said") as Element, over);
    await mount(draw("Two."));
  }

  it("is scrolled clear of the button it would lie over", async () => {
    await answered({ top: 320, bottom: 400 }, true);
    expect(window.scrollBy).toHaveBeenCalledWith(0, 18);
  });

  it("is brought in from below the window, as far as the button stays on it", async () => {
    await answered({ top: 380, bottom: 460 }, true);
    expect(window.scrollBy).toHaveBeenCalledWith(0, 68);
  });

  it("leaves the page alone for a press that was somewhere else", async () => {
    await answered({ top: 380, bottom: 460 }, false);
    expect(window.scrollBy).not.toHaveBeenCalled();
  });
});

describe("showing older entries", () => {
  const said = () => document.getElementById("announcer")?.textContent;
  const texts = (n: number) =>
    Array.from({ length: n }, (_, i) => ({ key: `k${i}`, from_number: "+15550000000", to_number: "+15550000001", body: `Text ${i}`, segments: 1, state: "delivered", detail: "", created_at: "2026-12-30T10:00:00Z" }));
  const sms = (n: number, older: boolean) => ({ can_send: true, brands: [], campaigns: [], numbers: [], opt_ins: 0, opt_outs: 0, consents: [], messages: texts(n), inbound: [], older_texts: older });

  async function pressOlder(name: string) {
    const older = button(name);
    older.focus();
    await act(async () => older.click());
    await settle();
  }

  it("puts the keyboard on the first new text when the button goes with the last of them, and says how many came", async () => {
    server.texting.mockResolvedValueOnce(sms(2, true)).mockResolvedValue(sms(5, false));
    await mount(<TextingPanel />);
    await pressOlder("Show older texts");
    expect(document.activeElement?.tagName).toBe("LI");
    expect(document.activeElement?.textContent).toContain("Text 2");
    await vi.waitFor(() => expect(said()).toBe("3 older texts shown."));
  });

  it("leaves the keyboard on the button while there are more", async () => {
    server.texting.mockResolvedValueOnce(sms(2, true)).mockResolvedValue(sms(5, true));
    await mount(<TextingPanel />);
    await pressOlder("Show older texts");
    expect(document.activeElement?.textContent).toBe("Show older texts");
    await vi.waitFor(() => expect(said()).toBe("3 older texts shown."));
  });

  it("does the same for older posts", async () => {
    const posts = (n: number) => Array.from({ length: n }, (_, i) => ({ id: `p${i}`, network: "bluesky", account: "a.bsky.social", text: `Post ${i}`, title: "", link: "", image_url: "", state: "published", detail: "", publish_at: "2026-12-30T10:00:00Z", published_at: "2026-12-30T10:00:00Z", remote_id: "" }));
    server.social.mockResolvedValueOnce({ accounts: [], posts: posts(2), older: true }).mockResolvedValue({ accounts: [], posts: posts(4), older: false });
    await mount(<PublishPanel />);
    await pressOlder("Show older posts");
    expect(document.activeElement?.tagName).toBe("LI");
    expect(document.activeElement?.textContent).toContain("Post 2");
    await vi.waitFor(() => expect(said()).toBe("2 older posts shown."));
  });
});

describe("dismissing the answer to a removal", () => {
  it("goes back to the heading of the section the removed button was in, not to the empty notice", async () => {
    const promo = { id: "p1", sku: null, name: null, startsOn: "2031-03-01", endsOn: "2031-03-03", factor: 2, note: null };
    const plan = (promos: unknown[]) => ({ ok: true, plan: { tenantName: "Alpha", asOf: "2026-12-30", summary: { variants: 0, shortages: 0, toReorder: 0, bestSellers: 0, rising: 0, slowMovers: 0 }, lines: [], alerts: [], orders: [], promos } });
    actions.loadPlanAction.mockResolvedValueOnce(plan([promo])).mockResolvedValue(plan([]));
    actions.removePromoAction.mockResolvedValue({ ok: true });
    await mount(<InventoryPanel />);
    const remove = [...host.querySelectorAll("button")].find((b) => b.textContent === "Remove") as HTMLButtonElement;
    remove.focus();
    await act(async () => remove.click());
    await settle();
    expect(document.activeElement?.textContent).toContain("Promotion removed.");
    await act(async () => button("Dismiss").click());
    await settle();
    expect(document.activeElement).toBe(host.querySelector("h2#promo"));
  });
});

describe("tabbing inside an answer pinned to the window", () => {
  it("does not scroll the page to clear a button that is already stuck there", () => {
    expect(readFileSync("app/inventory/inventory.css", "utf-8")).toContain(":not(:has(.answers :focus)) { scroll-padding-top:");
    expect(readFileSync("app/globals.css", "utf-8")).toContain(":not(:has(.said :focus)) { scroll-padding-bottom:");
  });
});
