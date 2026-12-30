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
    expect(errorText(failure, "Request failed")).toBe("This key may not do that (role viewer may not write:sync). Use a key with a higher role.");
    expect(errorText(new TypeError("offline"), "Request failed")).toBe("Request failed");
  });
});

describe("a refusal the server wrote as a sentence", () => {
  it("is shown as it is, with no brackets round it and no higher role to look for", () => {
    for (const [status, sentence] of [
      [403, "That agency key was not accepted."],
      [422, "Give the store's myshopify.com address, like example.myshopify.com."],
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
