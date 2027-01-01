/** A NUL character in what a person typed, on the paths where this web server itself writes to the database or compares against it. */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { POST } from "@/app/api/calls/[name]/route";
import { presetSchema } from "@/lib/replicache/preset";
import { normalise } from "@/lib/server/search";

const seen = vi.hoisted(() => ({ addPromo: vi.fn(), account: vi.fn() }));
vi.mock("@/lib/server/calls", () => ({ CALLS: { addPromo: seen.addPromo, account: seen.account } }));

const post = (name: string, body: string) =>
  POST(new Request(`http://hub.test/api/calls/${name}`, { method: "POST", headers: { "content-type": "application/json" }, body }), { params: Promise.resolve({ name }) });

beforeEach(() => {
  seen.addPromo.mockReset().mockResolvedValue({ ok: true, promoId: "p1" });
  seen.account.mockReset().mockResolvedValue({ state: "refused" });
});

describe("a NUL character", () => {
  it("is refused in words before a call is run", async () => {
    const answer = await post("addPromo", JSON.stringify({ apiKey: "aah_key_123", note: "a\u0000b" }));
    expect(await answer.json()).toMatchObject({ ok: false, code: "invalid_input", message: expect.stringContaining("cannot be saved") });
    expect(seen.addPromo).not.toHaveBeenCalled();
  });

  it("is looked for at any depth, and text that only looks like one is kept", async () => {
    await post("addPromo", JSON.stringify({ lines: [{ note: ["\u0000"] }] }));
    expect(seen.addPromo).not.toHaveBeenCalled();
    await post("addPromo", JSON.stringify({ note: "a\\u0000b" }));
    expect(seen.addPromo).toHaveBeenCalledWith({ note: "a\\u0000b" });
  });

  it("is refused the same way as half of a character pair, and a whole pair is kept", async () => {
    const answer = await post("addPromo", JSON.stringify({ apiKey: "aah_key_123", note: "a\ud800b" }));
    expect(await answer.json()).toMatchObject({ ok: false, code: "invalid_input", message: expect.stringContaining("cannot be saved") });
    expect(seen.addPromo).not.toHaveBeenCalled();
    await post("addPromo", JSON.stringify({ note: "face \ud83d\ude00" }));
    expect(seen.addPromo).toHaveBeenCalledWith({ note: "face \ud83d\ude00" });
  });

  it("leaves the key check to answer about the key", async () => {
    const answer = await post("account", JSON.stringify({ apiKey: "aah_key\u0000123" }));
    expect(await answer.json()).toEqual({ state: "refused" });
  });

  it("is taken out of a preset's name, which is sent from a queue that cannot be answered", () => {
    const preset = { id: "abcdefgh", format: "csv", includeSummary: false };
    expect(presetSchema.parse({ ...preset, name: "Month\u0000 end" }).name).toBe("Month end");
    expect(presetSchema.safeParse({ ...preset, name: "\u0000 " }).success).toBe(false);
  });

  it("is taken out of a search before it reaches the database", () => {
    expect(normalise("Rye\u0000 Bread")).toBe("rye bread");
  });
});
