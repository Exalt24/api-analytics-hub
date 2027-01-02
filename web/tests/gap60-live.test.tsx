// @vitest-environment jsdom
/** A save that is refused keeps what was typed, here and after a visit to another page. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DisputesSection } from "@/components/operations/DisputesSection";
import { focusOn } from "@/lib/focus";

const server = vi.hoisted(() => ({ me: vi.fn(), disputes: vi.fn(), saveDisputeFacts: vi.fn() }));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...server } };
});
vi.mock("next/link", () => ({ default: (props: React.AnchorHTMLAttributes<HTMLAnchorElement>) => <a {...props} /> }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;

const dispute = { connection_id: "c1", store: "demo.myshopify.com", dispute_id: "d1", order_id: "9", order_name: "#1009", status: "needs_response", reason: "fraudulent", amount: 20, currency: "USD", evidence_due_by: "2027-02-01T00:00:00Z", bucket: "later", facts: {}, typed: {}, hours_left: 700, contact_customer_first: false, missing: [], have: [] };

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  for (const mock of Object.values(server)) mock.mockReset();
  server.me.mockResolvedValue({ role: "admin", account: "Alpha", slug: "alpha" });
  server.disputes.mockResolvedValue({ stores: [], others: [], left: [], evidence: {}, stats: { total: 1, at_stake: {}, win_rate_pct: null }, queue: [dispute] });
  window.scrollBy = vi.fn() as unknown as typeof window.scrollBy;
  Element.prototype.scrollIntoView = () => undefined;
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
  document.getElementById("announcer")?.remove();
});

const wait = () => act(async () => new Promise((done) => setTimeout(done, 30)));
const mount = async () => {
  await act(async () => root.render(<DisputesSection canRun />));
  await wait();
};
const form = () => host.querySelector<HTMLFormElement>('form[aria-label="Facts for order #1009"]')!;
const boxes = () => [...form().querySelectorAll<HTMLInputElement>("input")];
const press = async () => {
  const button = [...form().querySelectorAll("button")].find((b) => b.textContent === "Save facts")!;
  await act(async () => {
    button.focus();
    button.click();
  });
  await wait();
};
// as a person types: the box changes and says so
const type = (box: HTMLInputElement, words: string) =>
  act(() => {
    box.value = words;
    box.dispatchEvent(new Event("input", { bubbles: true }));
  });
const comeBack = async () => {
  await act(async () => root.unmount());
  root = createRoot(host);
  await mount();
};

describe("a refused save of dispute facts", () => {
  const typed = () => boxes().map((box) => box.value).filter(Boolean);

  it("keeps what was typed, and the list is not drawn again over it", async () => {
    await mount();
    const [first] = boxes().filter((box) => box.type === "text" && box.inputMode !== "numeric" && box.inputMode !== "decimal");
    const count = boxes().find((box) => box.inputMode === "numeric")!;
    type(first, "billing address matched");
    type(count, "about five");
    await press();
    expect(host.textContent).toContain("write a whole number.");
    expect(server.saveDisputeFacts).not.toHaveBeenCalled();
    expect(server.disputes).toHaveBeenCalledTimes(1);
    expect(typed()).toEqual(expect.arrayContaining(["billing address matched", "about five"]));
    await comeBack();
    expect(typed()).toEqual(expect.arrayContaining(["billing address matched", "about five"]));
  });

  it("forgets the typed words once they are saved", async () => {
    server.saveDisputeFacts.mockResolvedValue({});
    await mount();
    type(boxes().find((box) => box.inputMode === "numeric")!, "5");
    await press();
    expect(server.saveDisputeFacts).toHaveBeenCalledWith("c1", "d1", expect.any(Object), expect.any(Object));
    await comeBack();
    expect(typed()).toEqual([]);
  });
});

describe("an answer that arrives after the person has gone on", () => {
  const box = (name: string) => host.appendChild(Object.assign(document.createElement("input"), { name }));
  const send = () => {
    const form = host.appendChild(document.createElement("form"));
    form.addEventListener("submit", (event) => event.preventDefault());
    const button = form.appendChild(document.createElement("button"));
    act(() => button.click());
  };
  const answer = () => host.appendChild(document.createElement("p"));

  it("leaves them in the box they are typing in", () => {
    const find = box("find");
    send();
    act(() => {
      find.focus();
      find.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(focusOn(answer())).toBe(false);
    expect(document.activeElement).toBe(find);
  });

  it("leaves them where Tab took them", () => {
    const store = box("store");
    send();
    act(() => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "Tab" }));
      store.focus();
    });
    expect(focusOn(answer())).toBe(false);
    expect(document.activeElement).toBe(store);
  });

  it("goes to the words when they are still where they pressed Enter", () => {
    const to = box("to");
    act(() => {
      to.focus();
      to.dispatchEvent(new Event("input", { bubbles: true }));
      to.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    });
    const words = answer();
    expect(focusOn(words)).toBe(true);
    expect(document.activeElement).toBe(words);
  });
});
