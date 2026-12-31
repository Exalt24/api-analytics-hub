/**
 * The presets store is closed when the key changes, and a sync still running on it then rejects with "Closed". Nothing was listening, so the
 * page reported an uncaught error (seen after a second key was refused and the first one came back).
 */
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { createPresetStore, syncStore, type PresetStore } from "@/lib/replicache/client";

const open = (apiKey: string) => createPresetStore({ apiKey, kvStore: "mem", pullInterval: null });

describe.each([
  { what: "a take", options: { send: false } },
  { what: "a send", options: {} },
  { what: "a send at once", options: { now: true } },
])("$what on a store that is closed", ({ what, options }) => {
  it("ends quietly when it was closed while it ran", async () => {
    const rep = open(`aah_closed_during ${what}`);
    const running = syncStore(rep, options);
    void rep.close();
    await expect(running).resolves.toBeUndefined();
  });

  it("ends quietly when it was already closed", async () => {
    const rep = open(`aah_closed_before ${what}`);
    await rep.close();
    await expect(syncStore(rep, options)).resolves.toBeUndefined();
  });
});

it("still fails for a store that is open", async () => {
  const rep = { closed: false, pull: () => Promise.reject(new Error("broken")) } as unknown as PresetStore;
  await expect(syncStore(rep, { send: false })).rejects.toThrow("broken");
});

it("is the only way a component syncs the store", () => {
  const direct = (readdirSync("components", { recursive: true }) as string[])
    .filter((name) => name.endsWith(".tsx"))
    .filter((name) => {
      const source = readFileSync(join("components", name), "utf-8");
      return source.includes("@/lib/replicache/client") && /\b(rep|store)\??\.(pull|push)\(/.test(source);
    });
  expect(direct).toEqual([]);
});
