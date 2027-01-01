/** A dashboard call that gets no answer ends in a plain message and not in an endless spinner. */
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, api, errorText } from "@/lib/api";
import { WAIT_LIMIT_MS } from "@/lib/time-limit";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("the time limit on a dashboard call", () => {
  it("waits 90 seconds, long enough for a sleeping backend, then aborts and says it took too long", async () => {
    vi.useFakeTimers();
    let signal: AbortSignal | undefined;
    vi.stubGlobal("fetch", (_url: string, init: RequestInit) => {
      signal = init.signal ?? undefined;
      return new Promise<Response>((_, reject) => signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError"))));
    });
    let failure: unknown;
    void api.kpis(7).catch((err: unknown) => (failure = err));
    await vi.advanceTimersByTimeAsync(WAIT_LIMIT_MS - 1);
    expect(failure).toBeUndefined();
    await vi.advanceTimersByTimeAsync(1);
    expect(WAIT_LIMIT_MS).toBe(90_000);
    expect(signal?.aborted).toBe(true);
    expect(failure).toBeInstanceOf(ApiError);
    expect(errorText(failure, "Request failed")).toBe("The server took too long to answer. Try again.");
  });

  it("still shows the status with the server's own reason", async () => {
    vi.stubGlobal("fetch", async () => new Response(JSON.stringify({ detail: "role viewer may not write:sync" }), { status: 403 }));
    const failure = await api.syncNow("c", 7).catch((err: unknown) => err);
    expect(errorText(failure, "Request failed")).toBe("This key may not do that. Use a key with a higher role.");
    expect(errorText(new TypeError("offline"), "Request failed")).toBe("Request failed");
  });
});

describe("a refusal the server wrote as a sentence", () => {
  it("is shown as it is, with no brackets round it and no higher role to look for", () => {
    for (const [status, sentence] of [
      [403, "That agency key was not accepted."],
      [422, "Give the store's myshopify.com address, like example.myshopify.com."],
      [422, "17TRACK did not accept that. Check what you typed and try again."], // a name that begins with a digit
    ] as const) {
      expect(errorText(new ApiError(status, sentence), "Request failed")).toBe(sentence);
    }
    expect(errorText(new ApiError(404, "no such key"), "Request failed")).toBe("The request was refused (no such key).");
  });
});

describe("a saved key with a character no key has", () => {
  it("is said to be refused, and nothing is sent", async () => {
    const sent = vi.fn();
    vi.stubGlobal("fetch", sent);
    vi.stubGlobal("window", { localStorage: { getItem: () => "aah_admin_key_1\u200b\u2026" }, dispatchEvent: () => true });
    const failure = await api.me().catch((err: unknown) => err);
    expect(failure).toBeInstanceOf(ApiError);
    expect((failure as ApiError).status).toBe(401);
    expect(errorText(failure, "Could not reach the server.")).toContain("was not accepted");
    expect(sent).not.toHaveBeenCalled();
  });
});

describe("a refusal the server wrote as a list of fields (422)", () => {
  const refused = async (detail: unknown) => {
    vi.stubGlobal("fetch", async () => new Response(JSON.stringify({ detail }), { status: 422 }));
    const failure = await api.sendText({ from_number: "+15550000001", to_number: "12345", text: "hi", key: "k" }).catch((err: unknown) => err);
    return errorText(failure, "Request failed");
  };

  it("calls the number of a stop request by its own box, not the consent form's", async () => {
    vi.stubGlobal("fetch", async () => new Response(JSON.stringify({ detail: [{ type: "string_pattern_mismatch", loc: ["body", "recipient"], msg: "String should match pattern" }] }), { status: 422 }));
    const failure = await api.recordStop("12345").catch((err: unknown) => err);
    expect(errorText(failure, "Request failed")).toBe("Number that asked to stop: write the number with its country code, like +15551234567.");
    expect((failure as { fields: string[] }).fields).toEqual(["recipient"]);
  });

  it("says which field is wrong and the form it takes", async () => {
    expect(await refused([{ type: "string_pattern_mismatch", loc: ["body", "to_number"], msg: "String should match pattern", ctx: { pattern: "^\\+[1-9]\\d{7,14}$" } }])).toBe(
      "To: write the number with its country code, like +15551234567.",
    );
    expect(await refused([{ type: "string_pattern_mismatch", loc: ["body", "brand_id"], msg: "String should match pattern", ctx: { pattern: "^[A-Za-z0-9_.-]{1,64}$" } }])).toBe(
      "Brand short name: use up to 64 letters, digits, dots or hyphens, with no spaces.",
    );
  });

  it("names every field that is wrong, with the length or the choice it takes", async () => {
    expect(
      await refused([
        { type: "string_too_short", loc: ["body", "opt_out_reply"], msg: "String should have at least 1 character", ctx: { min_length: 1 } },
        { type: "string_too_long", loc: ["body", "tax_id"], msg: "String should have at most 32 characters", ctx: { max_length: 32 } },
        { type: "enum", loc: ["body", "type"], msg: "Input should be 'standard' or 'sole_proprietor'", ctx: { expected: "'standard' or 'sole_proprietor'" } },
        { type: "missing", loc: ["body", "help_reply"], msg: "Field required" },
      ]),
    ).toBe("Answer to STOP: write at least 1 character. Tax id: keep it to 32 characters or fewer. Type: choose 'standard' or 'sole_proprietor'. Answer to HELP: this is needed.");
    expect(await refused([{ type: "datetime_parsing", loc: ["body", "publish_at"], msg: "Input should be a valid datetime" }])).toBe("Time: input should be a valid datetime.");
  });
});
