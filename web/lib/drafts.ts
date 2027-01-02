/**
 * What was typed into a form that makes something is kept in this tab, for the key it was typed under, across a trip to another page or a
 * reload. A password is never kept, and a file cannot be: its name is handed back so that the page can ask for it again.
 */
import { useCallback, useEffect, useRef, useState, type Dispatch, type SetStateAction } from "react";
import { focusOn } from "@/lib/focus";
import { keep, recall } from "@/lib/remember";

interface Draft {
  owner: string;
  boxes: Record<string, string | boolean>;
  files: string[];
  /** For a form that changes something held now: what each box showed when it was typed over. */
  was?: Record<string, string | boolean>;
}

const PREFIX = "draft:";
const NOT_KEPT = new Set(["password", "hidden", "submit", "button", "reset"]);
type Box = HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement;

/** Whose words these are, without the key itself being written down a second time. */
function owner(): string {
  let sum = 2166136261;
  for (const letter of window.localStorage.getItem("apiKey") ?? "") sum = Math.imul(sum ^ letter.charCodeAt(0), 16777619);
  return String(sum >>> 0);
}

const isDraft = (value: unknown): value is Draft => typeof value === "object" && value !== null && typeof (value as Draft).owner === "string" && typeof (value as Draft).boxes === "object";

const boxesOf = (form: HTMLFormElement) => [...form.querySelectorAll<Box>("input[name], textarea[name], select[name]")].filter((box) => !NOT_KEPT.has(box.type));
const ticks = (box: Box): box is HTMLInputElement => box.type === "checkbox" || box.type === "radio";
const slot = (box: Box) => (ticks(box) ? `${box.name}=${box.value}` : box.name);

/** A box nobody changed is not kept, so that a return shows what is held now and never puts an older value over it. */
function untouched(box: Box): boolean {
  if (ticks(box)) return box.checked === box.defaultChecked;
  if (box instanceof HTMLSelectElement) return box.selectedIndex === Math.max(0, [...box.options].findIndex((option) => option.defaultSelected));
  return box.value === box.defaultValue;
}

/** What a box shows with nothing typed in it: the value held when the form was drawn. */
const held = (box: Box): string | boolean =>
  ticks(box) ? box.defaultChecked : box instanceof HTMLSelectElement ? ([...box.options].find((option) => option.defaultSelected) ?? box.options[0])?.value ?? "" : box.defaultValue;

const UNSAVED = "[data-unsaved]";

/** On a form that changes something held now, words brought back would read as what is in force. It says they are not, with the way to what is. */
function markUnsaved(form: HTMLFormElement, moved: boolean): void {
  if (form.querySelector(UNSAVED)) return;
  const note = document.createElement("p");
  note.className = "muted small";
  note.dataset.unsaved = "1";
  const back = document.createElement("button");
  back.type = "button";
  back.className = "linkish";
  back.textContent = "Show what is saved";
  back.addEventListener("click", () => {
    form.reset();
    dropDraft(form);
    focusOn(form.querySelector<HTMLElement>('input:not([type="hidden"]), select, textarea'));
  });
  // someone saved over what this was typed on: saving these words now would undo theirs, which a person has to know before they do it
  note.append(moved ? "Not saved yet. What is saved has changed since you typed, and saving puts yours over it. " : "Not saved yet. These boxes show what you had typed. ", back);
  form.prepend(note);
}

const clearUnsaved = (form: HTMLFormElement) => form.querySelector(UNSAVED)?.remove();

/** Keeps what the boxes of a form hold now. A form no `draft` ref was given is left alone. */
export function redraft(form: HTMLFormElement | null | undefined): void {
  const name = form?.dataset.draft;
  if (!form || !name) return;
  const draft: Draft = { owner: owner(), boxes: {}, files: [] };
  const earlier = form.dataset.edits ? recall(PREFIX + name, isDraft)?.was : undefined;
  for (const box of boxesOf(form)) {
    if (box.type === "file") {
      const file = (box as HTMLInputElement).files?.[0];
      if (file) draft.files.push(file.name);
    } else if (!untouched(box)) {
      draft.boxes[slot(box)] = ticks(box) ? box.checked : box.value;
      if (form.dataset.edits) (draft.was ??= {})[slot(box)] = earlier?.[slot(box)] ?? held(box);
    }
  }
  keep(PREFIX + name, draft.files.length || Object.keys(draft.boxes).length ? draft : null);
}

/** Forgets a form's words while they are on their way: put back by a return to the page, one more press would send them twice. */
export function dropDraft(form: HTMLFormElement | null | undefined): void {
  if (!form?.dataset.draft) return;
  keep(PREFIX + form.dataset.draft, null);
  clearUnsaved(form);
}

/** What a form does with its words once they are taken: one that changes something held now shows that, and one that makes something keeps what it did not empty. */
export function settle(form: HTMLFormElement | null | undefined): void {
  if (form?.dataset.edits) dropDraft(form);
  else redraft(form);
}

/** Signing out leaves nothing typed behind. */
export function forgetDrafts(): void {
  try {
    for (const name of Object.keys(window.sessionStorage)) if (name.startsWith(PREFIX)) window.sessionStorage.removeItem(name);
  } catch {
    /* nothing was kept */
  }
}

const lostFiles = new Map<string, (files: string[]) => void>();
const refs = new Map<string, (form: HTMLFormElement | null) => (() => void) | undefined>();

/** The `ref` of a form whose words are kept under `name`. `lost` is told the names of files that have to be chosen again. */
export function draft(name: string, lost?: (files: string[]) => void): (form: HTMLFormElement | null) => (() => void) | undefined {
  if (lost) lostFiles.set(name, lost);
  let ref = refs.get(name);
  if (!ref) {
    ref = (form) => {
      if (!form) return undefined;
      form.dataset.draft = name;
      const kept = recall(PREFIX + name, isDraft);
      if (kept && kept.owner === owner()) {
        for (const box of boxesOf(form)) {
          const value = kept.boxes[slot(box)];
          if (box.type === "file" || value === undefined) continue;
          if (ticks(box)) box.checked = value === true;
          else if (!(box instanceof HTMLSelectElement) || [...box.options].some((option) => option.value === value)) box.value = String(value);
          else {
            // what was picked is gone: left alone, the box would show the first entry as if that had been picked
            box.selectedIndex = -1;
            box.dataset.nothing = "1";
          }
        }
        if (kept.files?.length) lostFiles.get(name)?.(kept.files);
      }
      const changed = () => boxesOf(form).some((box) => box.type !== "file" && !untouched(box));
      const moved = () => boxesOf(form).some((box) => kept?.was?.[slot(box)] !== undefined && kept.was[slot(box)] !== held(box));
      if (form.dataset.edits && kept && changed()) markUnsaved(form, moved());
      const typed = () => {
        redraft(form);
        if (!changed()) clearUnsaved(form);
      };
      form.addEventListener("input", typed);
      form.addEventListener("change", typed);
      return () => {
        form.removeEventListener("input", typed);
        form.removeEventListener("change", typed);
      };
    };
    refs.set(name, ref);
  }
  return ref;
}

/** `draft` for a form that changes something already held, whose boxes are drawn from it. */
export function editDraft(name: string): (form: HTMLFormElement | null) => (() => void) | undefined {
  let ref = editRefs.get(name);
  if (!ref) {
    ref = (form) => {
      if (form) form.dataset.edits = "1";
      return draft(name)(form);
    };
    editRefs.set(name, ref);
  }
  return ref;
}
const editRefs = new Map<string, (form: HTMLFormElement | null) => (() => void) | undefined>();

interface Held {
  owner: string;
  value: unknown;
}

const isHeld = (value: unknown): value is Held => typeof value === "object" && value !== null && typeof (value as Held).owner === "string" && "value" in value;

/**
 * `useState` for a box that React holds: what was typed is there again after a trip to another page. The third item is called as the words are
 * sent; it forgets them, and what it returns writes them down again for a send that was refused.
 */
export function useKept<T>(name: string, initial: T): [T, Dispatch<SetStateAction<T>>, () => () => void] {
  const [value, setValue] = useState(initial);
  const now = useRef(value);
  now.current = value;
  const first = useRef(JSON.stringify(initial));
  const write = useCallback(
    (next: T) => keep(PREFIX + name, JSON.stringify(next) === first.current ? null : { owner: owner(), value: next }),
    [name],
  );
  useEffect(() => {
    const kept = recall(PREFIX + name, isHeld);
    if (!kept || kept.owner !== owner()) return;
    now.current = kept.value as T;
    setValue(kept.value as T);
  }, [name]);
  const set = useCallback(
    (next: SetStateAction<T>) => {
      now.current = typeof next === "function" ? (next as (was: T) => T)(now.current) : next;
      write(now.current);
      setValue(now.current);
    },
    [write],
  );
  const hold = useCallback(() => {
    keep(PREFIX + name, null);
    return () => write(now.current);
  }, [name, write]);
  return [value, set, hold];
}
