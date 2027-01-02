// @vitest-environment jsdom
/**
 * Where the keyboard goes after "Try again" in a page's own error box, which sits directly in main: it used to land on the page title,
 * ten stops back.
 */
import { act, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FocusKeeper } from "@/components/FocusKeeper";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;

beforeEach(() => {
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
});

type Answer = "loads" | "fails again" | "is still coming";

let finish: () => void = () => undefined;

function Page({ answer }: { answer: Answer }) {
  const [state, setState] = useState<"failed" | "waiting" | "loaded" | "failed again">("failed");
  finish = () => setState("loaded");
  const press = () => setState(answer === "loads" ? "loaded" : answer === "fails again" ? "failed again" : "waiting");
  return (
    <main>
      <h1>Signing</h1>
      {state === "failed" || state === "failed again" ? (
        <div className="error" key={state}>
          <span role="alert">Could not be loaded.</span>
          <button type="button" onClick={press}>
            Try again
          </button>
        </div>
      ) : null}
      {state === "loaded" ? (
        <section aria-labelledby="requests">
          <h2 id="requests">Requests</h2>
        </section>
      ) : null}
    </main>
  );
}

const press = async (answer: Answer) => {
  await act(async () => root.render(
    <>
      <FocusKeeper />
      <Page answer={answer} />
    </>,
  ));
  const button = host.querySelector("button") as HTMLButtonElement;
  await act(async () => {
    button.focus();
    button.click();
  });
};
const focused = async (words: string) =>
  vi.waitFor(() => expect(`${document.activeElement?.tagName}: ${document.activeElement?.textContent}`).toBe(words), { timeout: 2_000 });

describe("Try again in the page's error box", () => {
  it("goes to the heading of what loaded, not to the page title", async () => {
    await press("loads");
    await focused("H2: Requests");
  });

  it("goes to the failure said again, beside the new Try again", async () => {
    await press("fails again");
    await vi.waitFor(() => expect(document.activeElement).toBe(host.querySelector(".error")), { timeout: 2_000 });
  });

  it("waits for what was asked for, then goes to its heading", async () => {
    await press("is still coming");
    await new Promise((done) => setTimeout(done, 150));
    await act(async () => finish());
    await focused("H2: Requests");
  });
});
