// @vitest-environment jsdom
/** What the keyboard and a screen reader get: words that are not talked over, marks that go with their sentence, and a box and a row that stay in view. */
import { afterEach, describe, expect, it, vi } from "vitest";
import { announce, ANNOUNCER_ID } from "@/lib/announce";
import { clearMarks, markBox } from "@/lib/boxes";
import { focusOn, holdPlace } from "@/lib/focus";

const said = () => document.getElementById(ANNOUNCER_ID)?.textContent;

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  document.body.innerHTML = "";
});

describe("a waiting line", () => {
  it("does not talk over a refusal that has not been said yet", () => {
    vi.useFakeTimers();
    announce("Write a whole number.");
    const takeBack = announce("Saving.", true);
    takeBack();
    vi.advanceTimersByTime(100);
    expect(said()).toBe("Write a whole number.");
  });

  it("is still said when nothing else is waiting, and gives way to what comes after", () => {
    vi.useFakeTimers();
    announce("Saving.", true);
    vi.advanceTimersByTime(100);
    expect(said()).toBe("Saving.");
    announce("Saved.");
    vi.advanceTimersByTime(100);
    expect(said()).toBe("Saved.");
    const takeBack = announce("Copied.");
    takeBack();
    announce("Reading.", true);
    vi.advanceTimersByTime(100);
    expect(said()).toBe("Reading.");
  });
});

describe("a mark on a box", () => {
  it("goes with the sentence it points at, and leaves another sentence's mark", () => {
    document.body.innerHTML = '<form id="a"><input name="order" aria-describedby="hint"></form><form id="b"><input name="other"></form>';
    const [a, b] = [...document.querySelectorAll("form")];
    markBox(a, "order", "refused-1");
    markBox(b, "other", "refused-2");
    clearMarks(document.body, "refused-1");
    const [order, other] = [...document.querySelectorAll("input")];
    expect([order.getAttribute("aria-invalid"), order.getAttribute("aria-describedby")]).toEqual([null, "hint"]);
    expect([other.getAttribute("aria-invalid"), other.getAttribute("aria-describedby")]).toEqual(["true", "refused-2"]);
  });
});

describe("what stays in view", () => {
  it("shows the cell that names a row whole when the table was left scrolled sideways", () => {
    document.body.innerHTML = '<div class="table-wrap"><table><tbody><tr><th>1003</th><td>x</td></tr></tbody></table></div>';
    const wrap = document.querySelector<HTMLElement>(".table-wrap")!;
    wrap.scrollLeft = 25;
    focusOn(document.querySelector<HTMLElement>("td"));
    expect(wrap.scrollLeft).toBe(25);
    focusOn(document.querySelector<HTMLElement>("th"));
    expect(wrap.scrollLeft).toBe(0);
  });

  it("scrolls by as much as a form box was pushed down by what arrived above it", () => {
    document.body.innerHTML = "<form><input></form>";
    const box = document.querySelector("input")!;
    let top = 700;
    vi.spyOn(box, "getBoundingClientRect").mockImplementation(() => ({ top }) as DOMRect);
    vi.stubGlobal("requestAnimationFrame", (run: () => void) => run());
    const scrolled = vi.spyOn(window, "scrollBy").mockImplementation(() => undefined);
    box.focus();
    const settle = holdPlace();
    top = 761;
    settle();
    expect(scrolled).toHaveBeenCalledWith(0, 61);
  });
});
