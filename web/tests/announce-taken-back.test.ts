// @vitest-environment jsdom
/** Words that were not said yet are taken back when what they were about has already left the page. */
import { describe, expect, it, vi } from "vitest";
import { ANNOUNCER_ID, announce } from "@/lib/announce";

const said = () => document.getElementById(ANNOUNCER_ID)?.textContent;

describe("announce", () => {
  it("says nothing that was taken back, and taking back old words leaves newer ones", () => {
    vi.useFakeTimers();
    announce("Saving the supplier.")();
    vi.advanceTimersByTime(100);
    expect(said()).toBe("");
    const old = announce("Loading.");
    announce("Saved.");
    old();
    vi.advanceTimersByTime(100);
    expect(said()).toBe("Saved.");
    vi.useRealTimers();
  });
});
