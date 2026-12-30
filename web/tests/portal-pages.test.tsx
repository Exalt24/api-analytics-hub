/**
 * The client portal's two pages as they are rendered: the first run, an empty list and a failed one, readable times, and
 * declining a signature as two presses with the consequence between them. The key check, the database and the signing
 * backend are stand-ins.
 */
import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";
import PortalPage from "@/app/portal/[slug]/page";
import SignPage from "@/app/portal/[slug]/sign/[id]/page";

const seen = vi.hoisted(() => ({ key: "", signing: vi.fn(), open: vi.fn() }));
vi.mock("next/headers", () => ({
  cookies: async () => ({ get: () => (seen.key ? { value: seen.key } : undefined) }),
  headers: async () => new Headers(),
}));
vi.mock("@/lib/server/db", async (original) => ({ ...(await original<object>()), getDb: async () => ({}) }));
vi.mock("@/lib/portal", async (original) => ({
  ...(await original<object>()),
  authorizePortal: async () => ({ ok: true, tenant: { id: "t1", name: "Alpha Outfitters" }, principal: { role: "viewer" } }),
  readPortalSummary: async () => ({ snapshots: 4, latestDay: "2026-10-03" }),
}));
vi.mock("@/lib/esign", async (original) => ({ ...(await original<object>()), listSigningRequests: seen.signing, openSigningRequest: seen.open }));

const ID = "00000000-0000-4000-8000-000000000001";
const home = async (error?: string) => renderToStaticMarkup(await PortalPage({ params: Promise.resolve({ slug: "alpha" }), searchParams: Promise.resolve(error ? { error } : {}) }));
const sign = async () => renderToStaticMarkup(await SignPage({ params: Promise.resolve({ slug: "alpha", id: ID }), searchParams: Promise.resolve({}) }));

beforeEach(() => {
  seen.key = "aah_portal_test_key";
  seen.signing.mockReset().mockResolvedValue({ ok: true, value: [] });
  seen.open.mockReset();
});

describe("the portal home page", () => {
  it("tells a new visitor the three steps before asking for the key", async () => {
    seen.key = "";
    const html = await home("1");
    expect(html.match(/<li>/g)).toHaveLength(3);
    expect(html).toContain("That key does not open this portal. Paste the whole key your agency sent.");
    expect(html).toContain('maxLength="200"');
  });

  it("says when no document is waiting", async () => {
    expect(await home()).toContain("No document is waiting. New ones show here.");
  });

  it("says when the documents could not be loaded, and offers to try again", async () => {
    seen.signing.mockResolvedValue({ ok: false, status: 503, message: "upstream said no" });
    const html = await home();
    expect(html).toContain("Your documents could not be loaded.");
    expect(html).toContain("Try again");
    expect(html).not.toContain("upstream said no");
  });

  it("lists the ones waiting for a signature first", async () => {
    seen.signing.mockResolvedValue({
      ok: true,
      value: [
        { id: "a", document_name: "Old terms", status: "signed" },
        { id: "b", document_name: "New terms", status: "pending" },
      ],
    });
    const html = await home();
    expect(html.indexOf("New terms")).toBeLessThan(html.indexOf("Old terms"));
  });
});

describe("the signing page", () => {
  beforeEach(() => {
    seen.open.mockResolvedValue({
      ok: true,
      value: {
        id: ID,
        document_name: "Service terms",
        signer_name: "Dana Whitfield",
        status: "pending",
        expires_at: "2026-12-01T09:30:00.123456+00:00",
        document_sha256: "a".repeat(64),
        document_bytes: 1200,
        consent_version: "v1",
        consent_text: "I consent.",
        signature: null,
      },
    });
  });

  it("writes the expiry as a readable UTC time and bounds the typed name", async () => {
    const html = await sign();
    expect(html).toContain("Expires 2026-12-01 09:30 UTC.");
    expect(html).not.toContain("123456");
    expect(html).toContain('maxLength="200"');
    expect(html).toContain("Type it as it appears above: Dana Whitfield");
  });

  it("asks before declining: the decline button sits behind a disclosure that says it cannot be undone", async () => {
    const html = await sign();
    const ask = html.slice(html.indexOf("<details"), html.indexOf("</details>"));
    expect(ask).toContain("<summary>Decline</summary>");
    expect(ask).toContain("It cannot be undone.");
    expect(ask).toContain('value="decline"');
    expect(html.match(/value="decline"/g)).toHaveLength(1);
  });
});
