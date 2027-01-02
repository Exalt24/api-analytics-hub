/** Every form says what becomes of what was typed in it when the person goes to another page and comes back. */
import { readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

const folder = path.resolve(__dirname, "..", "components");

/** The opening tag of each form of a file, with the line it starts on. A `>` inside braces belongs to the code in them. */
function forms(text: string): { line: number; tag: string }[] {
  return [...text.matchAll(/<form\b/g)].map((match) => {
    let depth = 0;
    let end = match.index + match[0].length;
    for (; end < text.length; end += 1) {
      if (text[end] === "{") depth += 1;
      else if (text[end] === "}") depth -= 1;
      else if (text[end] === ">" && depth === 0 && text[end - 1] !== "=") break;
    }
    return { line: text.slice(0, match.index).split("\n").length, tag: text.slice(match.index, end + 1) };
  });
}

const KEEPS = /ref=\{(draft|editDraft|kept|ref\})|data-kept="state"|data-forgets="[^"]+"/;

describe("forms", () => {
  it("each keeps what was typed, or says why not", () => {
    const all = readdirSync(folder, { recursive: true, encoding: "utf8" })
      .filter((name) => name.endsWith(".tsx"))
      .flatMap((name) => forms(readFileSync(path.join(folder, name), "utf8")).map((form) => ({ ...form, name })));
    expect(all.length).toBeGreaterThan(30);
    expect(all.filter((form) => !KEEPS.test(form.tag)).map((form) => `${form.name}:${form.line}`)).toEqual([]);
  });
});
