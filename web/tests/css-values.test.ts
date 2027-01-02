/** A colour or size that is named and never defined is dropped by the browser without a word, as the edge of the document to sign was. */
import { readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

const root = path.resolve(__dirname, "..");
const sources = ["app", "components", "lib"].flatMap((folder) =>
  readdirSync(path.join(root, folder), { recursive: true, encoding: "utf8" })
    .filter((name) => /\.(css|ts|tsx)$/.test(name))
    .map((name) => readFileSync(path.join(root, folder, name), "utf8")),
);
/** Set by the libraries at run time. */
const SET_BY_A_LIBRARY = /^--radix-/;

describe("the named values of the stylesheets", () => {
  it("are all defined, or carry a value to fall back on", () => {
    const defined = new Set(sources.flatMap((text) => [...text.matchAll(/(--[\w-]+)["']?\s*:/g), ...text.matchAll(/variable:\s*["'](--[\w-]+)/g)].map((m) => m[1])));
    const used = sources.flatMap((text) => [...text.matchAll(/var\(\s*(--[\w-]+)\s*\)/g)].map((m) => m[1]));
    expect(used.length).toBeGreaterThan(20);
    expect([...new Set(used)].filter((name) => !defined.has(name) && !SET_BY_A_LIBRARY.test(name))).toEqual([]);
  });

  it("leave a document to be signed at its full length, so that no clause is below an edge nobody sees", () => {
    const css = readFileSync(path.join(root, "app", "globals.css"), "utf8");
    expect(/^\.document \{[^}]*\}/m.exec(css)?.[0]).not.toContain("max-height");
  });
});
