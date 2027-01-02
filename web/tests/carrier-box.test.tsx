// @vitest-environment jsdom
/** A carrier's code is found by its name, and what was picked is kept like any typed word. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { CarrierBox } from "@/components/operations/CarrierBox";
import { draft } from "@/lib/drafts";

const server = vi.hoisted(() => ({ carriers: vi.fn() }));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...server } };
});

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;

const page = (
  <form ref={draft("test-carrier")}>
    <CarrierBox label="Carrier code" />
  </form>
);

beforeEach(async () => {
  window.sessionStorage.clear();
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  server.carriers.mockReset();
  vi.useFakeTimers();
  await visit();
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.useRealTimers();
});

async function visit() {
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  await act(async () => root.render(page));
}

const box = () => host.querySelector<HTMLInputElement>('[name="carrier"]') as HTMLInputElement;
async function type(value: string) {
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set?.call(box(), value);
    box().dispatchEvent(new Event("input", { bubbles: true }));
  });
  await act(async () => void (await vi.advanceTimersByTimeAsync(350)));
}

describe("the carrier box", () => {
  it("offers the carriers with that name and puts the picked code in the box", async () => {
    server.carriers.mockResolvedValue({ total: 10, carriers: [{ code: 7041, name: "DHL Paket", country: "DE" }] });
    await type("dhl");
    expect(server.carriers).toHaveBeenCalledWith("dhl");
    expect(host.textContent).toContain("9 more. Type more of the name.");
    const pick = [...host.querySelectorAll("button")].find((b) => b.textContent === "DHL Paket (DE): 7041");
    await act(async () => pick?.click());
    expect(box().value).toBe("7041");
    expect(host.querySelector("ul")).toBeNull();
    act(() => root.unmount());
    host.remove();
    await visit();
    expect(box().value).toBe("7041");
  });

  it("asks nothing for a number or a single letter", async () => {
    await type("7041");
    await type("d");
    expect(server.carriers).not.toHaveBeenCalled();
  });

  it("says when no carrier has the name, and when the list could not be read", async () => {
    server.carriers.mockResolvedValueOnce({ total: 0, carriers: [] }).mockRejectedValueOnce(new Error("down"));
    await type("zzzz");
    expect(host.textContent).toContain("No carrier has that name.");
    await type("zzzzz");
    expect(host.textContent).toContain("Could not reach the server.");
  });
});
