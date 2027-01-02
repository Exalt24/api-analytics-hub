/** No component turns a press away in silence because another is on its way: it answers through useOnePress or says why not here. */
import { readdirSync, readFileSync } from "node:fs";
import { join, relative } from "node:path";
import { describe, expect, it } from "vitest";

const ROOT = join(__dirname, "..", "components");
const BARE = /\bif \(.*((?<!["\'])\b(busy|uploading|sending|saving)\b(?!["\'])|\b(working|running|asked)\.current\b).*\)\s*(return\b[^;]*;|[a-z]+\.preventDefault\(\);)/;
const bare = (line: string) => BARE.test(line) && !line.includes("turnedAway");

/** Each is the same press twice, or is not a press. A new one needs its own reason. */
const ALLOWED: Record<string, { count: number; why: string }> = {
  "DeliveriesPanel.tsx": { count: 1, why: "one button, so a second press is the same press" },
  "SearchPanel.tsx": { count: 1, why: "the reader both a sync and a search use; the search box answers before it" },
  "SigningPanel.tsx": { count: 1, why: "the same download of the same row pressed twice" },
  "SyncButton.tsx": { count: 3, why: "two readers of the log, and the click after it has answered" },
};

const files = (dir: string): string[] => readdirSync(dir, { withFileTypes: true }).flatMap((e) => (e.isDirectory() ? files(join(dir, e.name)) : e.name.endsWith(".tsx") ? [join(dir, e.name)] : []));

describe("a press made while another is on its way", () => {
  it("is recognised in the shapes that dropped one", () => {
    for (const line of ["    if (busy) return;", "    if (busy || !apiKey) return;", "    if (!apiKey || busy) return false;", "    if (uploading) return;", "                if (busy || uploading) e.preventDefault();"]) expect(bare(line), line).toBe(true);
    for (const line of ['    if (one.turnedAway("test")) return;', "    if (busy) {", '    if (state === "sent") return;', '    if (state === "queued" || state === "sending") return { said, retry: false };']) expect(bare(line), line).toBe(false);
  });

  it("is never turned away in silence by a component", () => {
    const found: Record<string, number> = {};
    for (const path of files(ROOT)) {
      const count = readFileSync(path, "utf8").split("\n").filter(bare).length;
      if (count) found[relative(ROOT, path).replaceAll("\\", "/")] = count;
    }
    expect(found).toEqual(Object.fromEntries(Object.entries(ALLOWED).map(([name, { count }]) => [name, count])));
  });
});
