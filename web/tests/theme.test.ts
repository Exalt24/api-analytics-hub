/**
 * The colours and the focus ring, read from the stylesheets: text stays readable in both schemes, every colour comes from a token,
 * and keyboard focus is always drawn.
 */
import { readFileSync, readdirSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const read = (path: string) => readFileSync(fileURLToPath(new URL(`../${path}`, import.meta.url)), "utf8");
const globals = read("app/globals.css");

function tokens(block: string): Record<string, string> {
  return Object.fromEntries([...block.matchAll(/--([a-z-]+):\s*(#[0-9a-f]{6})/g)].map((m) => [m[1] as string, m[2] as string]));
}

const light = tokens(globals.slice(globals.indexOf(":root"), globals.indexOf("@media (prefers-color-scheme: dark)")));
const dark = tokens(globals.slice(globals.indexOf("@media (prefers-color-scheme: dark)"), globals.indexOf("}\n}", globals.indexOf("@media (prefers-color-scheme: dark)")) + 1));

function luminance(hex: string): number {
  const [r = 0, g = 0, b = 0] = [1, 3, 5].map((i) => {
    const c = parseInt(hex.slice(i, i + 2), 16) / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrast(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x) as [number, number];
  return (hi + 0.05) / (lo + 0.05);
}

/** Every text colour with every surface it is drawn on. */
const PAIRS: [string, string][] = [
  ...["fg", "muted", "accent", "good", "warn", "bad"].flatMap((text): [string, string][] => [
    [text, "bg"],
    [text, "card"],
  ]),
  ["on-accent", "accent"],
];

describe.each([
  ["light", light],
  ["dark", { ...light, ...dark }],
])("the %s colours", (_scheme, set) => {
  it.each(PAIRS)("%s on %s reads at 4.5 to 1 or better", (text, surface) => {
    expect(set[text], text).toBeDefined();
    expect(contrast(set[text] as string, set[surface] as string)).toBeGreaterThanOrEqual(4.5);
  });
});

describe("the stylesheets", () => {
  const sheets = readdirSync(fileURLToPath(new URL("../app", import.meta.url)), { recursive: true })
    .map(String)
    .filter((f) => f.endsWith(".css") && f !== "globals.css");

  it("take every colour from a token", () => {
    expect(sheets.length).toBeGreaterThan(0);
    for (const sheet of sheets) expect(read(`app/${sheet.replace(/\\/g, "/")}`), sheet).not.toMatch(/#[0-9a-fA-F]{3,8}\b/);
  });

  it("colour links from the tokens, so they read in the dark scheme too", () => {
    expect(globals).toMatch(/^a \{ color: var\(--accent\); \}/m);
  });

  it("draw keyboard focus on every control, the segmented buttons included", () => {
    expect(globals).toMatch(/:where\([^)]*button[^)]*\):focus-visible \{ outline: 2px solid var\(--accent\)/);
    expect(globals).toContain(".seg:focus-visible");
    expect(globals).not.toMatch(/outline:\s*(none|0)\b/);
  });
});

describe.each([
  ["light", light],
  ["dark", { ...light, ...dark }],
])("the %s control outlines", (_scheme, set) => {
  // an input border, a select border and the track of a switch that is off are how a control is found: 3 to 1 against what is around it
  it.each(["bg", "card"])("stand out from %s at 3 to 1 or better", (surface) => {
    expect(contrast(set.control as string, set[surface] as string)).toBeGreaterThanOrEqual(3);
  });

  it("stand out from the switch's white thumb at 3 to 1 or better", () => {
    expect(contrast(set.control as string, "#ffffff")).toBeGreaterThanOrEqual(3);
  });
});

describe("the controls the browser and the kit draw", () => {
  it("tells the browser both schemes are handled, so its date and month pickers are not dark on dark", () => {
    expect(globals).toMatch(/color-scheme:\s*light dark;/);
  });

  it("draws the off switch and the fields in the control colour, not the hairline one", () => {
    expect(read("components/ui/switch.tsx")).toContain("data-[state=unchecked]:bg-control");
    for (const file of ["components/ui/input.tsx", "components/ui/select.tsx"]) expect(read(file), file).toContain("border-control");
    for (const sheet of ["app/globals.css", "app/inventory/inventory.css"]) expect(read(sheet), sheet).toContain("border: 1px solid var(--control)");
  });
});
