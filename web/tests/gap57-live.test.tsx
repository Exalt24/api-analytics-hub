// @vitest-environment jsdom
/** A settings form left without Save comes back with what was typed. It must say that this is not what is in force, and offer what is. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { draft, dropDraft, editDraft } from "@/lib/drafts";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;

beforeEach(() => {
  window.sessionStorage.clear();
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  window.scrollBy = (() => undefined) as typeof window.scrollBy;
  Element.prototype.scrollIntoView = () => undefined;
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
});

function Rules({ keep }: { keep: typeof editDraft }) {
  return (
    <form ref={keep("rules")} aria-label="Rules">
      <input type="checkbox" name="auto" defaultChecked />
      <input name="reply" defaultValue="It is $20." />
      <button type="submit">Save</button>
    </form>
  );
}
const show = (keep: typeof editDraft) => act(async () => root.render(<Rules keep={keep} />));
const leave = () => act(async () => root.render(<p>elsewhere</p>));
const box = (name: string) => host.querySelector<HTMLInputElement>(`input[name="${name}"]`)!;
const untickAndLeave = async (keep: typeof editDraft) => {
  await show(keep);
  await act(async () => box("auto").click());
  await leave();
  await show(keep);
};
const back = () => [...host.querySelectorAll("button")].find((b) => b.textContent === "Show what is saved");

describe("a settings form left without Save", () => {
  it("says it is not saved, and shows what is saved when asked", async () => {
    await untickAndLeave(editDraft);
    expect(box("auto").checked).toBe(false);
    expect(host.textContent).toContain("Not saved yet.");
    await act(async () => back()!.click());
    expect(box("auto").checked).toBe(true);
    expect(host.textContent).not.toContain("Not saved");
    expect(document.activeElement).toBe(box("auto"));
    await leave();
    await show(editDraft);
    expect(box("auto").checked).toBe(true);
    expect(host.textContent).not.toContain("Not saved");
  });

  it("drops the line when the boxes are put back by hand, and when they are sent", async () => {
    await untickAndLeave(editDraft);
    await act(async () => box("auto").click());
    expect(host.textContent).not.toContain("Not saved");
    await leave();
    await untickAndLeave(editDraft);
    await act(async () => dropDraft(host.querySelector("form")));
    expect(host.textContent).not.toContain("Not saved");
  });

  it("says nothing on a form that makes something new", async () => {
    await untickAndLeave(draft);
    expect(box("auto").checked).toBe(false);
    expect(host.textContent).not.toContain("Not saved");
  });
});