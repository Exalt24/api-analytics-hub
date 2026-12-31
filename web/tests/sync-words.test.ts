/** An outage is not told as a busy store: the server files both under rate_limited, with the retrier's own words to tell them apart. */
import { describe, expect, it } from "vitest";
import { runProblem } from "@/lib/sync-words";

const told = (error_detail: string) => runProblem({ error_code: "rate_limited", error_detail });

describe("why a sync could not finish", () => {
  it.each(["gave up after 3 attempts: HTTP 503", "asked to wait 90 seconds: HTTP 500", "gave up after 4 attempts: LWA HTTP 502"])("calls %s a fault at the store", (detail) => {
    expect(told(detail)).toContain("had a fault of its own");
  });

  it("calls a store that never answered unreachable", () => {
    expect(told("gave up after 3 attempts: transport failure (ConnectError)")).toContain("could not be reached");
  });

  it.each(["gave up after 3 attempts: HTTP 429", "asked to wait 90 seconds: HTTP 429", "rate limited"])("calls %s busy", (detail) => {
    expect(told(detail)).toContain("too busy");
  });
});
