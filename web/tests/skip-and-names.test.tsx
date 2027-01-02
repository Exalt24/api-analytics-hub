// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it } from "vitest";
import { SkipLink } from "@/components/SkipLink";
import { fileSpan } from "@/lib/kpis";

Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

describe("the first Tab stop", () => {
  it("moves the keyboard past the heading and the page links to what the page holds", async () => {
    document.body.innerHTML = '<div id="skip"></div><main><header><a href="/reports">Reports</a></header><section id="held">Figures</section></main>';
    const root = createRoot(document.getElementById("skip")!);
    await act(async () => root.render(<SkipLink />));
    const link = document.querySelector<HTMLAnchorElement>("#skip a")!;
    expect(link.textContent).toBe("Skip to content");
    await act(async () => link.click());
    expect(document.activeElement?.id).toBe("held");
    await act(async () => root.unmount());
  });
});

describe("a downloaded file's name", () => {
  it("says from which day it holds figures when that is later than was asked", () => {
    expect(fileSpan(null, 90, 1, null)).toBe("90-days");
    expect(fileSpan(null, 90, 1, "2026-12-01")).toBe("90-days-from-2026-12-01");
    expect(fileSpan("2026-11", 30, 1, null)).toBe("2026-11");
    expect(fileSpan("2026-11", 30, 12, null)).toBe("2026-11-from-2026-11-12");
  });
});
