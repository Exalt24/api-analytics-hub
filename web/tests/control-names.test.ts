import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import { parseAst } from "vite";
import { describe, expect, it } from "vitest";

const files = (dir: string): string[] =>
  readdirSync(join(__dirname, "..", dir), { withFileTypes: true }).flatMap((e) => (e.isDirectory() ? files(join(dir, e.name)) : e.name.endsWith(".tsx") ? [join(dir, e.name)] : []));

const words = (s: string) => s.toLowerCase().replace(/[^a-z0-9§]+/g, " ").trim();

// the parsed tree is read by the shape of its nodes: each has a type, and its children are whatever fields hold nodes
type Node = { type: string; start: number; end: number; value?: unknown; children?: Node[]; quasis?: { value: { cooked: string } }[]; openingElement?: Opening };
type Attribute = { type: string; start: number; end: number; name: { name: string }; value: Node };
type Opening = { name: { name: string }; attributes: Attribute[] };

function walk(value: unknown, visit: (node: Node) => boolean | void): void {
  if (Array.isArray(value)) return value.forEach((v) => walk(v, visit));
  if (!value || typeof value !== "object") return;
  if (typeof (value as Node).type === "string" && visit(value as Node) === false) return;
  Object.values(value).forEach((v) => walk(v, visit));
}

// every string a spoken name can be, with what is filled in at run time written as one mark
function names(value: unknown): string[] {
  const found: string[] = [];
  walk(value, (node) => {
    if (node.type === "BinaryExpression") return false; // what a condition compares with is never said
    if (node.type === "Literal" && typeof node.value === "string") found.push(node.value);
    if (node.type === "TemplateLiteral") {
      found.push(node.quasis!.map((q) => q.value.cooked).join("§"));
      return false;
    }
  });
  return found;
}

function elements(file: string): { source: string; found: Node[] } {
  const source = readFileSync(join(__dirname, "..", file), "utf8");
  const found: Node[] = [];
  walk(parseAst(source, { lang: "tsx" }), (node) => {
    if (node.type === "JSXElement") found.push(node);
  });
  return { source, found };
}

const tag = (node: Node): string => node.openingElement!.name.name;
const attribute = (node: Node, name: string): Attribute | undefined => node.openingElement!.attributes.find((p) => p.type === "JSXAttribute" && p.name.name === name);

describe("controls", () => {
  const all = [...files("components"), ...files("app")];

  it("has a spoken name that holds the words on the control, so a person can say what they see", () => {
    const wrong: string[] = [];
    let seen = 0;
    for (const file of all) {
      for (const node of elements(file).found) {
        const label = ["button", "a", "summary"].includes(tag(node)) ? attribute(node, "aria-label") : undefined;
        if (!label || !node.children!.every((c) => c.type === "JSXText")) continue;
        const shown = words(node.children!.map((c) => c.value).join(" "));
        if (!shown) continue;
        seen += 1;
        for (const name of names(label.value)) if (!words(name).includes(shown)) wrong.push(`${file}: "${shown}" is named "${name}"`);
      }
    }
    expect(seen).toBeGreaterThan(5);
    expect(wrong).toEqual([]);
  });

  it("keeps a box that saves on Enter able to hold the focus while it saves", () => {
    const wrong: string[] = [];
    let seen = 0;
    for (const file of all) {
      const { source, found } = elements(file);
      for (const node of found) {
        const keys = ["input", "textarea"].includes(tag(node)) ? attribute(node, "onKeyDown") : undefined;
        if (!keys || !source.slice(keys.start, keys.end).includes("onEnter(")) continue;
        seen += 1;
        if (attribute(node, "disabled")) wrong.push(`${file} at ${node.start}`);
      }
    }
    expect(seen).toBeGreaterThan(2);
    expect(wrong).toEqual([]);
  });
});
