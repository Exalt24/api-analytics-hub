// @vitest-environment jsdom
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { focusOn, holdPlace, intoView } from "@/lib/focus";

const nextFrame = () => new Promise((done) => requestAnimationFrame(() => setTimeout(done, 0)));
const sits = (el: Element, top: number, height = 20) => vi.spyOn(el, "getBoundingClientRect").mockReturnValue({ top, bottom: top + height } as DOMRect);
let scrolled: ReturnType<typeof vi.fn>;

beforeEach(() => {
  scrolled = vi.fn();
  window.scrollBy = scrolled as unknown as typeof window.scrollBy;
  document.body.innerHTML = '<p class="error" id="old">An older refusal</p><form><input id="box" /><span class="bad" id="here"></span></form><p class="ok-note" id="stale">Saved long ago</p>';
  window.dispatchEvent(new MouseEvent("click"));
});
afterEach(() => vi.restoreAllMocks());

const press = () => {
  const box = document.getElementById("box") as HTMLInputElement;
  box.focus();
  sits(box, 400);
  return holdPlace();
};
const drawn = (top: number) => {
  const said = document.createElement("div");
  said.className = "ok-note";
  said.textContent = "Request made";
  document.body.append(said);
  sits(said, top);
  return said;
};

describe("the answer to a press", () => {
  it("is the one the press drew, not one left standing after the form", async () => {
    const settle = press();
    sits(document.getElementById("stale")!, window.innerHeight + 900);
    drawn(window.innerHeight + 50);
    settle();
    await nextFrame();
    expect(scrolled).toHaveBeenLastCalledWith(0, 78);
  });

  it("is the form's own refusal when nothing new was drawn", async () => {
    document.getElementById("here")!.textContent = "Type a whole number";
    const settle = press();
    sits(document.getElementById("here")!, window.innerHeight + 10);
    sits(document.getElementById("stale")!, window.innerHeight + 900);
    settle();
    await nextFrame();
    expect(scrolled).toHaveBeenLastCalledWith(0, 38);
  });

  it.each([
    ["the wheel", () => window.dispatchEvent(new Event("wheel"))],
    ["a finger", () => window.dispatchEvent(new Event("touchmove"))],
    ["Page Down in a box", () => document.getElementById("box")!.dispatchEvent(new KeyboardEvent("keydown", { key: "PageDown", bubbles: true }))],
  ])("leaves the page where %s put it", async (_how, move) => {
    const settle = press();
    move();
    const said = drawn(window.innerHeight + 50);
    said.scrollIntoView = vi.fn();
    settle();
    intoView(said);
    const focus = vi.spyOn(said, "focus");
    focusOn(said);
    await nextFrame();
    expect(scrolled).not.toHaveBeenCalled();
    expect(said.scrollIntoView).not.toHaveBeenCalled();
    expect(focus).toHaveBeenLastCalledWith({ preventScroll: true });
  });

  it("is brought into view again after the next press", async () => {
    window.dispatchEvent(new Event("wheel"));
    window.dispatchEvent(new MouseEvent("click"));
    const settle = press();
    drawn(window.innerHeight + 50);
    settle();
    await nextFrame();
    expect(scrolled).toHaveBeenCalled();
  });
});

describe("every form that answers on the page keeps its place", () => {
  // the sign in box sits at the top of the page, with its answer beside it
  const ASIDE = new Set(["KeyGate.tsx"]);
  const files = (dir: string): string[] =>
    readdirSync(dir, { withFileTypes: true }).flatMap((e) => (e.isDirectory() ? files(join(dir, e.name)) : e.name.endsWith(".tsx") ? [join(dir, e.name)] : []));
  const forms = [...files("components"), ...files("app")].filter((f) => readFileSync(f, "utf8").includes("onSubmit={"));

  it("finds the forms", () => expect(forms.length).toBeGreaterThan(12));

  it.each(forms.filter((f) => !ASIDE.has(f.split(/[\\/]/).pop()!)))("%s", (file) => {
    expect(readFileSync(file, "utf8")).toMatch(/\b(held|holdPlace|usePress|useChange)\(/);
  });
});
