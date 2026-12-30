// Every box that takes a pasted key or token cleans it the same way, so one accepted on the dashboard is accepted on the portal.
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { cleanKey } from "@/lib/clean-key";

const UNSEEN = ["\u00AD", "\u200B", "\u200C", "\u200D", "\u2060", "\uFEFF", "\u00A0", " ", "\n", "\t"];

describe("a pasted key", () => {
  it.each(UNSEEN)("loses %j at either end", (c) => {
    expect(cleanKey(`${c}aah_key_1${c}`)).toBe("aah_key_1");
  });

  it.each(["components/KeyGate.tsx", "components/AccessPanel.tsx", "app/portal/[slug]/session/route.ts"])("is cleaned by %s", (file) => {
    expect(readFileSync(file, "utf8")).toContain("cleanKey");
  });
});
