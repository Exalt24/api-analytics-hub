// Strips the types from src/hub-events.ts with Node's own stripTypeScriptTypes and writes dist/hub-events.js (an ES module a page can load with <script type="module">).
// No bundler and no dependency: the source uses only syntax Node can strip. The size is printed so a change that makes the file grow is seen.
import { readFileSync, writeFileSync, mkdirSync } from "node:fs";
import { stripTypeScriptTypes } from "node:module";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const source = readFileSync(join(here, "src", "hub-events.ts"), "utf8");
const js = stripTypeScriptTypes(source, { mode: "strip" });
mkdirSync(join(here, "dist"), { recursive: true });
writeFileSync(join(here, "dist", "hub-events.js"), js);
console.log("dist/hub-events.js " + Buffer.byteLength(js) + " bytes");
