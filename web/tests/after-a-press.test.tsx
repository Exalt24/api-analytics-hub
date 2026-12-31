// @vitest-environment jsdom
/**
 * The keyboard review of 2026-12-31: a search that throws the page off its box, a new key drawn below the window, a saved promotion that jumps the
 * page, and an answer lying over its button. jsdom has no sizes, so the sizes are given here; e2e/after-a-press.spec.ts holds the same in a browser.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AccessPanel } from "@/components/AccessPanel";
import { InventoryPanel } from "@/components/InventoryPanel";
import { Said, type Change } from "@/components/operations/shared";
import { TextingPanel } from "@/components/TextingPanel";
import { holdPlace } from "@/lib/focus";

const server = vi.hoisted(() => ({ me: vi.fn(), texting: vi.fn(), access: vi.fn(), platforms: vi.fn(), createKey: vi.fn() }));
const actions = vi.hoisted(() => ({ loadPlanAction: vi.fn(), loadOrdersAction: vi.fn(), accountAction: vi.fn(), addPromoAction: vi.fn() }));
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
