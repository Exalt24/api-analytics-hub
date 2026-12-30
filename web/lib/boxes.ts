/**
 * The box a refusal is about: marked, tied to the words that say why, and given the focus. The mark stays until the form is sent again.
 */
import { focusOn } from "@/lib/focus";

export function markBox(form: HTMLFormElement, name: string, messageId: string): boolean {
  const box = form.elements.namedItem(name);
  if (!(box instanceof HTMLElement)) return false;
  const described = box.getAttribute("aria-describedby");
  if (described) box.dataset.described = described;
  box.dataset.marked = "true";
  box.setAttribute("aria-invalid", "true");
  box.setAttribute("aria-describedby", [described, messageId].filter(Boolean).join(" "));
  focusOn(box);
  return true;
}

export function clearMarks(form: HTMLFormElement): void {
  // only the marks made here: a form that marks a box through its own state would not get the mark back
  for (const box of form.querySelectorAll<HTMLElement>("[data-marked]")) {
    delete box.dataset.marked;
    box.removeAttribute("aria-invalid");
    if (box.dataset.described) box.setAttribute("aria-describedby", box.dataset.described);
    else box.removeAttribute("aria-describedby");
  }
}
