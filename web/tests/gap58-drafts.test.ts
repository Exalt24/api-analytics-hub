// @vitest-environment jsdom
/** Words brought back into an edit form say when what is saved has moved under them. */
import { beforeEach, describe, expect, it } from "vitest";
import { editDraft } from "@/lib/drafts";

const drawn = (name: string, saved: string): HTMLFormElement => {
  document.body.innerHTML = `<form><input name="use" value="${saved}"><select name="type"><option value="a" selected>A</option><option value="b">B</option></select></form>`;
  const form = document.querySelector("form")!;
  editDraft(name)(form);
  return form;
};
const type = (form: HTMLFormElement, words: string) => {
  const box = form.querySelector<HTMLInputElement>('[name="use"]')!;
  box.value = words;
  box.dispatchEvent(new Event("input", { bubbles: true }));
};
const note = () => document.querySelector("[data-unsaved]")?.textContent ?? "";

describe("a form left with words typed in it", () => {
  beforeEach(() => {
    window.sessionStorage.clear();
    window.localStorage.setItem("apiKey", "aah_admin_key_1");
  });

  it("says only that they are not saved while what is saved is the same", () => {
    type(drawn("same", "order updates"), "order and pickup updates");
    drawn("same", "order updates");
    expect(note()).toContain("These boxes show what you had typed.");
  });

  it("says what is saved has changed, and keeps saying it after more typing", () => {
    type(drawn("moved", "order updates"), "order and pickup updates");
    type(drawn("moved", "delivery updates"), "order, pickup and delivery");
    drawn("moved", "delivery updates");
    expect(note()).toContain("What is saved has changed since you typed");
  });
});
