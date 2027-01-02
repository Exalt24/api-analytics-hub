// @vitest-environment jsdom
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { focusOn, holdPlace, intoView, moved } from "@/lib/focus";
import { saveText } from "@/lib/report/download";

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

describe("after the person has moved the page", () => {
  const key = (on: string, name: string) => document.querySelector(on)!.dispatchEvent(new KeyboardEvent("keydown", { key: name, bubbles: true }));

  it("Enter in a box is a new press, though it sends neither a click nor a submit", () => {
    key("#box", "PageDown");
    expect(moved()).toBe(true);
    key("#box", "Enter");
    expect(moved()).toBe(false);
  });

  it("Enter in a text area is a new line, not a press", () => {
    document.body.insertAdjacentHTML("beforeend", '<textarea id="long"></textarea>');
    key("#box", "PageDown");
    key("#long", "Enter");
    expect(moved()).toBe(true);
  });

  it("the file that arrives is not a press, so the page is not pulled back", () => {
    URL.createObjectURL = () => "blob:x";
    URL.revokeObjectURL = () => undefined;
    window.dispatchEvent(new Event("wheel"));
    saveText("a,b", "report.csv", "text/csv");
    expect(moved()).toBe(true);
  });
});

/** The other half of the same promise: whatever else scrolls the page from code asks first. */
describe("every scroll made from code", () => {
  const made = ["components", "app"].flatMap((dir) => readdirSync(join(__dirname, "..", dir), { recursive: true, encoding: "utf8" }).filter((f) => f.endsWith(".tsx")).map((f) => join(__dirname, "..", dir, f)));
  const scrolling = made.filter((f) => /\bscrollBy\(|\.scrollIntoView\??\.?\(|\bscrollTo\(/.test(readFileSync(f, "utf8")));

  it("is found", () => expect(scrolling.length).toBeGreaterThan(1));

  it.each(scrolling)("%s asks whether the person has moved the page", (file) => {
    expect(readFileSync(file, "utf8")).toMatch(/\bmoved\(\)/);
  });
});

describe("the sections of Operations", () => {
  const read = (file: string) => readFileSync(join(__dirname, "..", "components", file), "utf8");
  const links = [...read("operations/OperationsPanel.tsx").matchAll(/href="#([a-z]+-heading)"/g)].map((m) => m[1]);

  it("each have a link, and each link lands on a heading that takes the focus", () => {
    const headings = readdirSync(join(__dirname, "..", "components", "operations"))
      .flatMap((f) => [...read("operations/" + f).matchAll(/<h2 id="([a-z]+-heading)"( tabIndex=\{-1\})?/g)])
      .map((m) => ({ id: m[1], takes: !!m[2] }));
    expect(headings.map((h) => h.id).sort()).toEqual([...links].sort());
    expect(headings.filter((h) => !h.takes)).toEqual([]);
  });

  it("include the one the dashboard's dispute line goes to", () => {
    const to = /href="\/operations#([a-z-]+)"/.exec(read("DisputesDue.tsx"))?.[1];
    expect(links).toContain(to);
  });
});

describe("a name beside what is typed", () => {
  it("every box of a shipment's edit form says which order it is for", () => {
    const form = readFileSync(join(__dirname, "..", "components", "operations", "ShipmentsSection.tsx"), "utf8");
    const labels = [...form.slice(form.indexOf("aria-label={`Edit order"), form.indexOf("Remove order")).matchAll(/<label className="field">\s*([^\n]+)|<CarrierBox label=\{`([^`]+)`\}/g)].map((m) => m[1] ?? m[2]);
    expect(labels).toHaveLength(3);
    for (const label of labels) expect(label).toMatch(/for order \$?\{s\.order_id\}/);
  });
});
