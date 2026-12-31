// @vitest-environment jsdom
/** The fourteenth review: a refusal marks the box it names, and the platforms are written as the Access page writes them. */
import { describe, expect, it } from "vitest";
import { PLATFORM_NAMES } from "@/lib/platforms";
import { signingDates } from "@/lib/esign";
import { markBox } from "@/lib/boxes";

describe("round fourteen", () => {
  it("names the platforms", () => {
    expect(PLATFORM_NAMES.google_ads).toBe("Google Ads");
    expect(PLATFORM_NAMES.meta).toBe("Meta Ads");
  });

  it("says why a document was declined", () => {
    const row = { status: "declined" as const, created_at: "2026-12-01T10:00:00Z", expires_at: "2026-12-31T10:00:00Z", declined_at: "2026-12-02T10:00:00Z", decline_reason: "The price is wrong" };
    expect(signingDates(row)).toMatch(/Declined .*\. Reason given: The price is wrong$/);
    expect(signingDates({ ...row, decline_reason: null })).not.toContain("Reason given");
  });

  it("marks a box and ties the sentence to it", () => {
    document.body.innerHTML = '<form><input name="receipt_date" /></form>';
    const form = document.querySelector("form")!;
    expect(markBox(form, "receipt_date", "why")).toBe(true);
    expect(form.querySelector("input")!.getAttribute("aria-invalid")).toBe("true");
  });
});