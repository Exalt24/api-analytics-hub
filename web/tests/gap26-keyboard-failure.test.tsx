// @vitest-environment jsdom
/**
 * The twenty sixth keyboard and failure review: a carrier code too large to store is refused at its box, an empty receipt file is said in
 * words, and a page the person has moved by any means is left where they put it, so an open menu stays on the screen.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ReceiptsSection } from "@/components/operations/ReceiptsSection";
import { ShipmentsSection } from "@/components/operations/ShipmentsSection";
import { holdPlace } from "@/lib/focus";

const server = vi.hoisted(() => ({ receipts: vi.fn(), addReceipt: vi.fn(), shipments: vi.fn(), addShipment: vi.fn() }));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...server } };
});

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;
const tick = () => act(async () => new Promise((done) => setTimeout(done, 20)));
const field = (name: string) => host.querySelector(`input[name="${name}"]`) as HTMLInputElement;

beforeEach(() => {
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  window.scrollBy = vi.fn() as unknown as typeof window.scrollBy;
  Element.prototype.scrollIntoView = vi.fn();
  server.receipts.mockReset().mockResolvedValue({ receipts: [], skipped: [], older: false });
  server.shipments.mockReset().mockResolvedValue({ shipments: [], older: false });
  server.addReceipt.mockReset().mockResolvedValue({ status: "ok" });
  server.addShipment.mockReset().mockResolvedValue({ order_id: "1005", status: "tracking" });
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.restoreAllMocks();
});

describe("a shipment's carrier code", () => {
  const follow = async (carrier: string) => {
    await act(async () => root.render(<ShipmentsSection canRun />));
    await tick();
    field("order_id").value = "1005";
    field("tracking_number").value = "LX123456789PH";
    field("carrier").value = carrier;
    field("carrier").focus(); // Enter is pressed from the box, which is how its form is known
    await act(async () => (host.querySelector('form[aria-label="Follow an order"]') as HTMLFormElement).requestSubmit());
    await tick();
  };

  it.each(["2147483648", "2151000000", "9999999999"])("%s is refused at its box before anything is sent", async (carrier) => {
    await follow(carrier);
    expect(server.addShipment).not.toHaveBeenCalled();
    expect(host.textContent).toContain("A carrier code is a number, from the 17TRACK carrier list.");
    expect(field("carrier").getAttribute("aria-invalid")).toBe("true");
    expect(host.textContent).not.toContain("may have been done");
  });

  it("goes through at the largest code that can be stored", async () => {
    await follow("2147483647");
    expect(server.addShipment).toHaveBeenCalledWith(expect.objectContaining({ carrier: 2147483647 }));
  });
});

describe("an empty receipt file", () => {
  it("is said in words and never sent", async () => {
    await act(async () => root.render(<ReceiptsSection canRun />));
    await tick();
    Object.defineProperty(field("file"), "files", { value: [new File([], "scan.jpg", { type: "image/jpeg" })], configurable: true });
    await act(async () => (host.querySelector('form[aria-label="Read a receipt"]') as HTMLFormElement).requestSubmit());
    await tick();
    expect(server.addReceipt).not.toHaveBeenCalled();
    expect(host.textContent).toContain("That file is empty.");
  });
});

describe("the page after a press, once the person has moved on", () => {
  const nextFrame = () => new Promise((done) => requestAnimationFrame(() => setTimeout(done, 0)));
  let scrolled: ReturnType<typeof vi.fn>;
  let button: HTMLButtonElement;
  /** Where the pressed button is on the screen, and how far the page is scrolled. */
  const at = (top: number, scrollY: number) => {
    vi.spyOn(button, "getBoundingClientRect").mockReturnValue({ top, bottom: top + 20 } as DOMRect);
    Object.defineProperty(window, "scrollY", { value: scrollY, configurable: true });
  };
  const redraw = async () => {
    document.body.append(document.createElement("div"));
    await nextFrame();
  };

  beforeEach(() => {
    scrolled = vi.fn();
    window.scrollBy = scrolled as unknown as typeof window.scrollBy;
    host.innerHTML = '<form><button type="submit">Export report</button></form>';
    window.dispatchEvent(new MouseEvent("click"));
    button = host.querySelector("button") as HTMLButtonElement;
    button.focus();
    at(400, 500);
  });
  afterEach(() => Object.defineProperty(window, "scrollY", { value: 0, configurable: true }));

  it("still holds the button when words arrive above it", async () => {
    const settle = holdPlace();
    settle();
    await nextFrame();
    at(460, 500);
    await redraw();
    expect(scrolled).toHaveBeenLastCalledWith(0, 60);
  });

  it("is left where a dragged scroll bar put it while the work ran", async () => {
    const settle = holdPlace();
    at(900, 0);
    settle();
    await nextFrame();
    await redraw();
    expect(scrolled).not.toHaveBeenCalled();
  });

  it("is left where a dragged scroll bar put it just after the work", async () => {
    const settle = holdPlace();
    settle();
    await nextFrame();
    at(900, 0);
    await redraw();
    await redraw();
    expect(scrolled).not.toHaveBeenCalled();
  });

  it("is not brought back to an answer below the window after the scroll bar was dragged away", async () => {
    host.innerHTML = '<form><p class="ok-note">Showing the newest.</p><button type="submit">Export report</button></form>';
    button = host.querySelector("button") as HTMLButtonElement;
    button.focus();
    at(400, 500);
    const answer = vi.spyOn(host.querySelector(".ok-note") as HTMLElement, "getBoundingClientRect");
    answer.mockReturnValue({ top: window.innerHeight + 10, bottom: window.innerHeight + 30 } as DOMRect);
    const settle = holdPlace();
    settle();
    await nextFrame();
    expect(scrolled).toHaveBeenCalledTimes(1); // the answer is brought into view the first time
    at(900, 0);
    await redraw();
    expect(scrolled).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["a press of the pointer", () => window.dispatchEvent(new Event("pointerdown"))],
    ["a key", () => button.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }))],
  ])("is not moved under %s, as when a menu is opened", async (_how, act_) => {
    const settle = holdPlace();
    settle();
    await nextFrame();
    act_();
    at(460, 500);
    await redraw();
    expect(scrolled).not.toHaveBeenCalled();
  });
});
