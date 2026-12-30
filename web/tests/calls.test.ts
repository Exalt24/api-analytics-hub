/**
 * The browser's calls to this app's own server: each is a request of its own, given up on when the person stops it or it takes too long,
 * and the address runs only what it names.
 */
import { afterEach, describe, expect, it, vi } from "vitest";
import { POST } from "@/app/api/calls/[name]/route";
import { call } from "@/lib/call";
import { TookTooLong, WAIT_LIMIT_MS } from "@/lib/time-limit";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

/** A server that answers nothing until the request is given up. */
function silent() {
  const sent: { url: string; signal: AbortSignal }[] = [];
  vi.stubGlobal("fetch", (url: string, init: RequestInit) => {
    const signal = init.signal as AbortSignal;
    sent.push({ url, signal });
    return new Promise((_, reject) => signal.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError"))));
  });
  return sent;
}

describe("a call", () => {
  it("is sent at once although an earlier one is still unanswered, and Stop gives up only its own", async () => {
    const sent = silent();
    const stop = new AbortController();
    const first = call("exportCsv", { a: 1 }, stop.signal);
    const second = call("addPromo", { b: 2 });
    second.catch(() => undefined);
    expect(sent.map((s) => s.url)).toEqual(["/api/calls/exportCsv", "/api/calls/addPromo"]);
    stop.abort();
    await expect(first).rejects.toThrow("aborted");
    expect(sent.map((s) => s.signal.aborted)).toEqual([true, false]);
  });

  it("is given up when it takes too long", async () => {
    vi.useFakeTimers();
    const sent = silent();
    const late = expect(call("loadPlan", {})).rejects.toBeInstanceOf(TookTooLong);
    await vi.advanceTimersByTimeAsync(WAIT_LIMIT_MS);
    await late;
    expect(sent[0]?.signal.aborted).toBe(true);
  });

  it("fails when the server does not answer it with a result", async () => {
    vi.stubGlobal("fetch", async () => new Response("no", { status: 500 }));
    await expect(call("loadPlan", {})).rejects.toThrow("500");
  });
});

const post = (name: string, body: string, type = "application/json") =>
  POST(new Request(`http://hub.test/api/calls/${name}`, { method: "POST", headers: { "Content-Type": type }, body }), { params: Promise.resolve({ name }) });

describe("the address the calls go to", () => {
  it("runs a named call and refuses a short key", async () => {
    const answer = await post("account", JSON.stringify({ apiKey: "short" }));
    expect([answer.status, await answer.json(), answer.headers.get("cache-control")]).toEqual([200, { state: "refused" }, "no-store"]);
  });

  it("refuses a name it does not know, another content type, an oversized body and a body it cannot read", async () => {
    for (const name of ["nothing", "constructor", "__proto__", "toString"]) expect((await post(name, "{}")).status, name).toBe(404);
    expect((await post("account", "apiKey=1", "application/x-www-form-urlencoded")).status).toBe(415);
    expect((await post("account", "{}", "text/plain")).status).toBe(415);
    expect((await post("account", JSON.stringify({ apiKey: "a".repeat(100_001) }))).status).toBe(413);
    expect((await post("account", "{")).status).toBe(400);
  });
});
