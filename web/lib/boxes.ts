/**
 * The box a refusal is about: marked, tied to the words that say why, and given the focus. The mark stays until the form is sent again.
 */
import { focusOn } from "@/lib/focus";

export function markBox(form: HTMLFormElement, name: string, messageId: string): boolean {
  const named = form.elements.namedItem(name);
  // several boxes of one name (tick boxes) come as a list: the first one shown is the one to go to
  const box = named instanceof Element || !named ? named : Array.from(named as RadioNodeList).find((one) => one instanceof HTMLElement && !one.closest("[hidden]"));
  if (!(box instanceof HTMLElement)) return false;
  const described = box.getAttribute("aria-describedby");
  if (described) box.dataset.described = described;
  box.dataset.marked = "true";
  box.setAttribute("aria-invalid", "true");
  box.setAttribute("aria-describedby", [described, messageId].filter(Boolean).join(" "));
  focusOn(box);
  return true;
}

/**
 * How many lines a box for stored words starts with. Browsers that can size a box to what is in it (`field-sizing`, in globals.css) need no
 * number; the others draw this many, which holds the words at the narrowest width.
 */
export const linesFor = (words: string): number => Math.min(10, Math.max(2, Math.ceil(words.length / 30)));

/**
 * Taken before a form is sent; the returned function empties it once the answer says it worked. Lists stay on what was chosen, since the next
 * entry usually goes to the same place, and a box typed in while the answer was on its way keeps the newer words. A list marked `data-fresh`
 * goes back to its first choice: it says what the new thing may do, and the next one must not get that without being asked.
 */
export function emptier(form: HTMLFormElement): () => void {
  const sent = [...form.querySelectorAll<HTMLInputElement | HTMLTextAreaElement>("input, textarea")].map((box) => ({ box, value: box.value, checked: (box as HTMLInputElement).checked }));
  const lists = [...form.querySelectorAll<HTMLSelectElement>("select[data-fresh]")].map((list) => ({ list, value: list.value }));
  return () => {
    for (const { list, value } of lists) {
      if (list.value === value) list.selectedIndex = Math.max(0, [...list.options].findIndex((option) => option.defaultSelected));
    }
    for (const { box, value, checked } of sent) {
      if (box instanceof HTMLInputElement && (box.type === "checkbox" || box.type === "radio")) {
        if (box.checked === checked) box.checked = box.defaultChecked;
      } else if (box.value === value) box.value = box.type === "file" ? "" : box.defaultValue;
    }
  };
}

/**
 * A save was refused because someone else changed the record. Boxes left as they were take the newer value, boxes typed in keep the words, and
 * what is returned is what the form now stands on, to be sent with the next save.
 */
export function takeNewer<T extends Record<string, string | boolean>>(form: HTMLFormElement, before: T, now: T): T {
  for (const [name, value] of Object.entries(now)) {
    const box = form.elements.namedItem(name) as HTMLInputElement | null;
    if (!box) continue;
    if (typeof value === "boolean") {
      if (box.checked === before[name]) box.checked = value;
    } else if (box.value === before[name]) box.value = value;
  }
  return now;
}

/** `messageId` narrows it to the marks that point at that sentence, for boxes in a form other than the one just pressed. */
export function clearMarks(within: ParentNode, messageId?: string): void {
  // only the marks made here: a form that marks a box through its own state would not get the mark back
  for (const box of within.querySelectorAll<HTMLElement>("[data-marked]")) {
    if (messageId && !box.getAttribute("aria-describedby")?.split(" ").includes(messageId)) continue;
    delete box.dataset.marked;
    box.removeAttribute("aria-invalid");
    if (box.dataset.described) box.setAttribute("aria-describedby", box.dataset.described);
    else box.removeAttribute("aria-describedby");
  }
}

/** What a box's label adds. `held` is a replace or a connect again, where the server keeps a plain setting whose box is left empty. */
export function boxNote(field: { optional?: boolean; secret: boolean; note?: string | null }, held?: boolean): string {
  // needed together with other boxes: "optional" would send someone into a refusal
  if (field.note) return ` (${field.note})`;
  if (field.optional) return " (optional)";
  if (held && !field.secret) return " (leave empty to keep it)";
  return "";
}
