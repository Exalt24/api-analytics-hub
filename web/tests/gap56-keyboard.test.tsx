// @vitest-environment jsdom
/** What a person on the keyboard or a screen reader is left with after a press that was refused: the keyboard on the refusal, the last words heard true, and nothing typed lost. */
import { act, useLayoutEffect } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FocusKeeper } from "@/components/FocusKeeper";
import { KeyGate } from "@/components/KeyGate";
import { PublishPanel } from "@/components/PublishPanel";
import { ShipmentsSection } from "@/components/operations/ShipmentsSection";
import { Waiting } from "@/components/Waiting";
import { ApiError } from "@/lib/api";

const server = vi.hoisted(() => ({ me: vi.fn(), social: vi.fn(), cancelPost: vi.fn(), shipments: vi.fn(), addShipment: vi.fn(), removeShipment: vi.fn() }));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...server } };
});
vi.mock("next/link", () => ({ default: (props: React.AnchorHTMLAttributes<HTMLAnchorElement>) => <a {...props} /> }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  for (const mock of Object.values(server)) mock.mockReset();
  server.me.mockResolvedValue({ role: "admin", account: "Alpha Outfitters", slug: "alpha", downloads: true });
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
  vi.useRealTimers();
});

const wait = (ms = 30) => act(async () => new Promise((done) => setTimeout(done, ms)));
const mount = async (node: React.ReactNode) => {
  await act(async () => root.render(node));
  await wait();
};
const labelled = (start: string) => [...host.querySelectorAll("button")].find((b) => b.getAttribute("aria-label")?.startsWith(start)) as HTMLButtonElement;

describe("a refusal for a row that another screen has taken away", () => {
  it("takes the keyboard, so the next row is not taken for what it is about", async () => {
    const post = (id: string, text: string, state = "queued") => ({ id, account_id: "a1", text, title: "", image_url: "", link: "", publish_at: "2099-01-01T09:00:00+00:00", state, result: "", url: null, detail: "", network: "bluesky", account: "alpha.bsky.social" });
    const social = (...posts: object[]) => ({ can_connect: true, networks: { bluesky: [] }, accounts: [{ id: "a1", network: "bluesky", account: "alpha.bsky.social", connected: true }], posts, older: false });
    server.social.mockResolvedValueOnce(social(post("p1", "Second gap post"), post("p2", "Third gap post"))).mockResolvedValue(social(post("p2", "Third gap post")));
    server.cancelPost.mockRejectedValue(new ApiError(409, "Only a post that is still waiting can be cancelled."));
    await mount(<><FocusKeeper /><PublishPanel /></>);
    const yes = labelled("Yes, cancel it: Second gap post");
    await act(async () => { yes.closest("details")!.open = true; });
    await act(async () => { yes.focus(); yes.click(); });
    await wait(200);
    expect(document.activeElement?.textContent).toBe("Only a post that is still waiting can be cancelled.");
  });
});

describe("an order that another screen removed while its boxes were typed in", () => {
  const row = (order_id: string) => ({ order_id, tracking_number: `LX${order_id}`, status: "tracking", customer_told: true, told_number: null, task_id: null, task_status: null, note: null, needs: null });
  const gone = "Order 1002 was removed since you saw it, so nothing was saved. To follow it again, add it under Follow an order.";

  it("says what had been typed, and takes the keyboard to where it says so", async () => {
    server.shipments.mockResolvedValueOnce({ shipments: [row("1002"), row("1003")], older: false }).mockResolvedValue({ shipments: [row("1003")], older: false });
    server.addShipment.mockRejectedValue(new ApiError(409, gone));
    await mount(<><FocusKeeper /><ShipmentsSection canRun /></>);
    const form = host.querySelector<HTMLFormElement>('form[aria-label="Edit order 1002"]')!;
    const box = form.querySelector<HTMLInputElement>('input[name="tracking_number"]')!;
    await act(async () => { form.closest("details")!.open = true; });
    box.value = "MY-NEW-TRACKING-123";
    await act(async () => { box.focus(); form.requestSubmit(); });
    await wait(200);
    const alert = host.querySelector('[role="alert"]');
    expect(alert?.textContent).toBe(`${gone} You had typed: MY-NEW-TRACKING-123.`);
    expect(document.activeElement).toBe(alert);
  });
});

describe("the waiting words", () => {
  it("are not said once the refusal is on the page", async () => {
    vi.useFakeTimers();
    // stands for the 50 ms passing after the refusal is drawn and before React's later cleanup
    function Refusal() {
      useLayoutEffect(() => { vi.advanceTimersByTime(60); }, []);
      return <div role="alert">Write the number with its country code.</div>;
    }
    await act(async () => root.render(<Waiting key="w" what="Erasing" />));
    await act(async () => root.render(<Refusal key="r" />));
    expect(document.getElementById("announcer")!.textContent).not.toContain("Erasing");
  });
});

describe("the same refused key pressed again", () => {
  it.each([["abc", "That key is too short. Paste all of it, at least 8 characters."], ["abcdefghij ķ", "That key was not accepted. Paste the whole key again."]])("is said again for %s", async (typed, words) => {
    window.localStorage.removeItem("apiKey");
    await mount(<KeyGate onSet={() => undefined} next="Read." account={{ state: "none" }} readOnly="A viewer key cannot start a sync." />);
    const box = host.querySelector<HTMLInputElement>("input")!;
    const enter = async () => {
      await act(async () => {
        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(box, typed);
        box.dispatchEvent(new Event("input", { bubbles: true }));
      });
      await act(async () => box.closest("form")!.requestSubmit());
      await wait(80);
    };
    await enter();
    expect(host.querySelector("#key-problem")?.textContent).toBe(words);
    const region = document.getElementById("announcer")!;
    region.textContent = "";
    await enter();
    expect(region.textContent).toBe(words);
  });
});