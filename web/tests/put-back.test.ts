// The mutation check never writes an old copy over an edit made while its fault was in the file (web/scripts/put_back.mjs).
import { describe, expect, it } from "vitest";

type Held = { before: string; after: string; edits: { find: string; replace: string }[] };

const script = "../scripts/put_back.mjs";
const { putBack } = (await import(script)) as { putBack: (now: string, held: Held) => { text: string; note: string } };

const held: Held = { before: "a\r\nkeep\r\n", after: "fault\nkeep\n", edits: [{ find: "a", replace: "fault" }] };

describe("putting a file back after a planted fault", () => {
  it("writes the old bytes over what the check itself wrote", () => {
    expect(putBack(held.after, held)).toEqual({ text: held.before, note: "" });
  });

  it("takes only the fault out of a file that was edited in the meantime", () => {
    const back = putBack("fault\nkeep\nadded by a person\n", held);
    expect(back.text).toBe("a\nkeep\nadded by a person\n");
    expect(back.note).toContain("the edit kept");
  });

  it("leaves the file alone and says so when the fault cannot be picked out", () => {
    const now = "fault fault\n";
    const back = putBack(now, held);
    expect(back.text).toBe(now);
    expect(back.note).toContain("git diff");
  });
});
