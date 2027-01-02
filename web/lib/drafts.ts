/**
 * What was typed into a form that makes something is kept in this tab, for the key it was typed under, across a trip to another page or a
 * reload. A password is never kept, and a file cannot be: its name is handed back so that the page can ask for it again.
 */
import { keep, recall } from "@/lib/remember";

interface Draft {
  owner: string;
  boxes: Record<string, string | boolean>;
  files: string[];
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

/** Keeps what the boxes of a form hold now. A form no `draft` ref was given is left alone. */
export function redraft(form: HTMLFormElement | null | undefined): void {
  const name = form?.dataset.draft;
  if (!form || !name) return;
  const draft: Draft = { owner: owner(), boxes: {}, files: [] };
  for (const box of boxesOf(form)) {
    if (box.type === "file") {
      const file = (box as HTMLInputElement).files?.[0];
      if (file) draft.files.push(file.name);
    } else draft.boxes[slot(box)] = ticks(box) ? box.checked : box.value;
  }
  keep(PREFIX + name, draft);
}

/** Forgets a form's words while they are on their way: put back by a return to the page, one more press would send them twice. */
export function dropDraft(form: HTMLFormElement | null | undefined): void {
  if (form?.dataset.draft) keep(PREFIX + form.dataset.draft, null);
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
        }
        if (kept.files?.length) lostFiles.get(name)?.(kept.files);
      }
      const typed = () => redraft(form);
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
