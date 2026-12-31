// @vitest-environment jsdom
import { describe, expect, it } from "vitest";
import { markBox } from "@/lib/boxes";

describe("a refusal about a list of tick boxes", () => {
  it("marks and focuses the first one shown", () => {
    document.body.innerHTML =
      '<form><label hidden><input type="checkbox" name="product" value="a"></label>' +
      '<label><input type="checkbox" name="product" value="b"></label><label><input type="checkbox" name="product" value="c"></label></form>';
    const form = document.querySelector("form")!;
    expect(markBox(form, "product", "why")).toBe(true);
    const shown = form.querySelector('input[value="b"]')!;
    expect(shown.getAttribute("aria-invalid")).toBe("true");
    expect(document.activeElement).toBe(shown);
    expect(form.querySelectorAll("[aria-invalid]")).toHaveLength(1);
    expect(markBox(form, "nothing", "why")).toBe(false);
  });
});