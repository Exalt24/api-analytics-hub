// @vitest-environment jsdom
/**
 * A second Enter or Space presses whatever has the focus. So the focus is moved from code in one place (lib/focus.ts), which never puts it on
 * a button unless a second press of it loses nothing. These read the source, so a button added later is held to the same.
 */
import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import { act, createElement } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it } from "vitest";
import { FocusHere } from "@/components/FocusHere";
import { focusOn } from "@/lib/focus";

const sources = ["app", "components", "lib"].flatMap((dir) =>
  readdirSync(dir, { recursive: true, encoding: "utf8" })
    .filter((f) => /\.tsx?$/.test(f))
    .map((f) => ({ path: join(dir, f).replaceAll("\\", "/"), text: readFileSync(join(dir, f), "utf8") })),
);

/** The opening tag each `autoFocus` sits in, up to the attribute and on to the end of its line. */
const drawnWithFocus = (text: string) =>
  [...text.matchAll(/\sautoFocus(?![\w:])/g)].map((m) => {
    const start = [...text.slice(0, m.index).matchAll(/<[A-Za-z]/g)].at(-1)?.index ?? 0;
    const end = text.indexOf("\n", m.index + 1);
    return text.slice(start, end);
  });

describe("the focus after an action", () => {
  it("is moved from code in one place only", () => {
    expect(sources.length).toBeGreaterThan(40);
    expect(sources.filter((s) => s.path !== "lib/focus.ts" && /\.focus\s*\(/.test(s.text)).map((s) => s.path)).toEqual([]);
  });

  it("is drawn onto no button unless pressing it again loses nothing", () => {
    const onButtons = sources.flatMap((s) => drawnWithFocus(s.text).filter((tag) => /^<(button|Button|a|Link|summary)\b/.test(tag)));
    expect(onButtons.length).toBeGreaterThan(0);
    expect(onButtons.filter((tag) => !tag.includes("data-again-safe"))).toEqual([]);
  });

  it("goes to the words beside a button, not onto it", () => {
    document.body.innerHTML = '<p id="words">Deleted it. <button>Undo</button></p><h2>Orders</h2><button id="ask">Cancel order</button>';
    const undo = document.querySelector("button") as HTMLButtonElement;
    focusOn(undo);
    expect(document.activeElement?.id).toBe("words");
    focusOn(document.querySelector("h2"));
    expect(document.activeElement?.tagName).toBe("H2");
    // said where it is called: pressing this one again only asks the question again
    focusOn(document.getElementById("ask"), true);
    expect(document.activeElement?.id).toBe("ask");
  });

  it("is taken by an answer only on the load that asked for it", async () => {
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    const took = async (hash: string) => {
      window.location.hash = hash;
      document.body.innerHTML = "<div></div>";
      const root = createRoot(document.querySelector("div") as HTMLDivElement);
      await act(async () => root.render(createElement(FocusHere, { place: "#searches", children: "Nothing like that." })));
      const taken = document.activeElement?.tagName === "P";
      await act(async () => root.unmount());
      return taken;
    };
    expect(await took("#searches")).toBe(true);
    expect(await took("")).toBe(true);
    // the month form keeps the search in the address and loads the figures: that press is not answered by the old search
    expect(await took("#figures")).toBe(false);
  });
});
