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

describe("the connector's own reason", () => {
  const said = (error_code: string, error_detail: string | null) => runProblem({ error_code, error_detail });

  it.each([
    ["upstream_broken", "rows name two currencies: EUR, USD"],
    ["upstream_broken", "invoice 7 has no CurrencyRef"],
    ["connector_error", "the shop sells in no market this app reads"],
    ["auth_revoked", "the API user has no access to sales orders (HTTP 403)"],
    ["auth_expired", "QuickBooks refused the access token. One pasted on its own stops working an hour after it is made."],
    ["protected_data_denied", "the Lazada seller account is banned"],
  ])("is shown with what %s means: %s", (code, detail) => {
    expect(said(code, detail)).toContain(`Details: ${detail}`);
  });

  it("does not tell a shop that is not Shopify to fill in Shopify's form", () => {
    expect(said("protected_data_denied", "the Lazada seller account is banned")).not.toContain("Shopify");
    expect(said("protected_data_denied", "This app is not approved to access the Customer object. See protected customer data.")).toContain("customer data form");
  });

  it.each(["unexpected", "lease_expired", "rate_limited"])("is left out for %s, whose words are the program's and not the store's", (code) => {
    expect(said(code, "KeyError('x')")).not.toContain("KeyError");
  });

  it("is cut short and kept to one line, since a store can answer with a whole page", () => {
    const words = said("upstream_broken", `unexpected status 404: <html>\n${"x".repeat(900)}`);
    expect(words.length).toBeLessThan(420);
    expect(words).not.toContain("\n");
    expect(words.endsWith("...")).toBe(true);
  });

  it("adds nothing when nothing was stored", () => {
    expect(said("upstream_broken", null)).toBe("The store sent an answer that could not be read.");
  });
});
