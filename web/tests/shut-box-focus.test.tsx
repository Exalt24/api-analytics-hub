// @vitest-environment jsdom
/**
 * Round 52: a save shut the box around the pressed Save button and left the keyboard on the page body, and the list of carrier names sat beside
 * its box and pushed the box down the screen while it was typed in. The server is a stand-in; jsdom has no layout, so the list is held to the class
 * that gives it a line of its own.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FocusKeeper } from "@/components/FocusKeeper";
import { CarrierBox } from "@/components/operations/CarrierBox";

const server = vi.hoisted(() => ({ carriers: vi.fn() }));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...server } };
});

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;

beforeEach(() => {
  server.carriers.mockReset();
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
});

const wait = (ms: number) => act(async () => new Promise((done) => setTimeout(done, ms)));

describe("a control shut inside a closed box", () => {
  it("hands the keyboard to the box, whose opening line is the next Tab", async () => {
    await act(async () =>
      root.render(
        <main>
          <FocusKeeper />
          <details open>
            <summary>Edit order 7</summary>
            <button type="button">Save</button>
          </details>
        </main>,
      ),
    );
    const box = host.querySelector("details") as HTMLDetailsElement;
    const save = host.querySelector("button") as HTMLButtonElement;
    act(() => save.focus());
    await act(async () => void box.removeAttribute("open"));
    await wait(150);
    // the box itself and not its line, as everywhere else: a press that repeats must not open it again (lib/focus.ts)
    expect(document.activeElement).toBe(box);
    expect(box.querySelector("summary")).not.toBeNull();
  });

  it("leaves the keyboard alone when the person shuts the box from its own line", async () => {
    await act(async () =>
      root.render(
        <main>
          <h2>Orders</h2>
          <FocusKeeper />
          <details open>
            <summary tabIndex={0}>Edit order 7</summary>
          </details>
        </main>,
      ),
    );
    const line = host.querySelector("summary") as HTMLElement;
    act(() => line.focus());
    await act(async () => void host.querySelector("details")?.removeAttribute("open"));
    await wait(150);
    expect(document.activeElement).toBe(line);
  });
});

describe("the list of carriers found by name", () => {
  it("takes a line of its own under the box", async () => {
    server.carriers.mockResolvedValue({ carriers: [{ code: 3011, name: "China Post", country: "CN" }], total: 1 });
    await act(async () =>
      root.render(
        <form className="signing-form">
          <CarrierBox label="Carrier code" />
        </form>,
      ),
    );
    const box = host.querySelector("input") as HTMLInputElement;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set?.call(box, "post");
      box.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await wait(400);
    const list = host.querySelector('ul[aria-label="Carriers named like post"]');
    expect(list?.parentElement?.classList.contains("under")).toBe(true);
    expect(list?.parentElement?.parentElement).toBe(host.querySelector("form"));
  });
});
