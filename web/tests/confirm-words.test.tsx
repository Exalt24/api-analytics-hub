// @vitest-environment jsdom
/** What a confirm block says is lost is tied to the buttons that do it, so a person who only tabs hears it with the button. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { ConfirmWords } from "@/components/ConfirmWords";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;

beforeEach(async () => {
  host = document.body.appendChild(document.createElement("div"));
  root = createRoot(host);
  await act(async () =>
    root.render(
      <>
        <ConfirmWords />
        <details className="ask">
          <summary>Disconnect</summary>
          <p>Syncing stops.</p>
          <button type="button">Yes, disconnect it</button>
          <p>The figures cannot be brought back.</p>
          <button type="button">Disconnect and delete</button>
        </details>
        <details className="ask">
          <summary>Rename</summary>
          <form>
            <label>
              <p>Name</p>
              <input />
            </label>
            <button type="button">Record</button>
          </form>
        </details>
      </>,
    ),
  );
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
});

const button = (label: string) => [...host.querySelectorAll("button")].find((b) => b.textContent === label)!;
const said = (label: string) => (button(label).getAttribute("aria-describedby") ?? "").split(" ").filter(Boolean).map((id) => document.getElementById(id)?.textContent);

describe("a confirm block", () => {
  it("describes each button by the warnings above it", async () => {
    await act(async () => button("Yes, disconnect it").focus());
    expect(said("Yes, disconnect it")).toEqual(["Syncing stops."]);
    expect(said("Disconnect and delete")).toEqual(["Syncing stops.", "The figures cannot be brought back."]);
  });

  it("leaves a button with no warning as it was", async () => {
    await act(async () => button("Record").focus());
    expect(button("Record").hasAttribute("aria-describedby")).toBe(false);
  });
});
