/**
 * The client portal's two pages as they are rendered: the first run, an empty list and a failed one, readable times, and
 * declining a signature as two presses with the consequence between them. The key check, the database and the signing
 * backend are stand-ins.
 */
import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";
import PortalPage from "@/app/portal/[slug]/page";
import SignPage from "@/app/portal/[slug]/sign/[id]/page";
import { POST as submit } from "@/app/portal/[slug]/sign/[id]/submit/route";

const seen = vi.hoisted(() => ({ key: "", draft: "", signing: vi.fn(), open: vi.fn(), access: vi.fn(), sign: vi.fn() }));
vi.mock("next/headers", () => ({
  cookies: async () => ({
    get: (name: string) => {
      const value = name === "sign_draft" ? seen.draft : seen.key;
      return value ? { value } : undefined;
    },
  }),
  headers: async () => new Headers(),
}));
vi.mock("@/lib/server/db", async (original) => ({ ...(await original<object>()), getDb: async () => ({}) }));
vi.mock("@/lib/portal", async (original) => ({
  ...(await original<object>()),
  authorizePortal: seen.access,
  readPortalSummary: async () => ({ snapshots: 4, latestDay: "2026-10-03" }),
}));
vi.mock("@/lib/esign", async (original) => ({ ...(await original<object>()), listSigningRequests: seen.signing, openSigningRequest: seen.open, signRequest: seen.sign }));

const ID = "00000000-0000-4000-8000-000000000001";
const home = async (error?: string) => renderToStaticMarkup(await PortalPage({ params: Promise.resolve({ slug: "alpha" }), searchParams: Promise.resolve(error ? { error } : {}) }));
const sign = async (query: { error?: string; done?: string } = {}) => renderToStaticMarkup(await SignPage({ params: Promise.resolve({ slug: "alpha", id: ID }), searchParams: Promise.resolve(query) }));
const CHECK_LATER = "The key could not be checked just now.";

beforeEach(() => {
  seen.key = "aah_portal_test_key";
  seen.draft = "";
  seen.access.mockReset().mockResolvedValue({ ok: true, tenant: { id: "t1", name: "Alpha Outfitters" }, principal: { role: "viewer" } });
  seen.sign.mockReset();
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

  it("says the key could not be checked when the database fails, and never that it is wrong", async () => {
    seen.access.mockResolvedValue({ ok: false, status: 503, message: "the key could not be checked" });
    for (const html of [await home(), await sign()]) {
      expect(html).toContain(CHECK_LATER);
      expect(html).not.toContain("does not open this portal");
    }
    seen.key = "";
    expect(await home("2")).toContain(CHECK_LATER);
  });

  it("shows nothing for an error code it does not know", async () => {
    seen.key = "";
    expect(await home("Your account is locked")).not.toContain('role="alert"');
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

describe("what the sign page takes from its address", () => {
  const request = (status: string) => ({
    ok: true,
    value: { id: ID, document_name: "Service terms", signer_name: "Dana Whitfield", status, expires_at: "2026-12-01T09:30:00+00:00", document_sha256: "a".repeat(64), document_bytes: 1200, consent_version: "v1", consent_text: "I consent.", signature: null },
  });
  const alert = (html: string) => /role="alert">([^<]*)</.exec(html)?.[1];
  const notice = (html: string) => /role="status">([^<]*)</.exec(html)?.[1];

  it("shows no words of the address, only its own sentence for a code", async () => {
    seen.open.mockResolvedValue(request("pending"));
    expect(alert(await sign({ error: "Call 0900 000 000 to unlock your account" }))).toBeUndefined();
    expect(alert(await sign({ error: "constructor" }))).toBeUndefined();
    expect(alert(await sign({ error: "name_mismatch" }))).toBe("The typed name is not the signer&#x27;s name.");
  });

  it("says signed only for a signed request, and declined only for a declined one", async () => {
    seen.open.mockResolvedValue(request("pending"));
    expect(notice(await sign({ done: "signed" }))).toBeUndefined();
    expect(notice(await sign({ done: "declined" }))).toBeUndefined();
    expect(alert(await sign({ error: "signed" }))).toBeUndefined();
    expect(alert(await sign({ error: "expired" }))).toBeUndefined();
    seen.open.mockResolvedValue(request("signed"));
    expect(notice(await sign({ done: "signed" }))).toContain("Signed.");
    expect(notice(await sign({ done: "declined" }))).toBeUndefined();
    expect(alert(await sign({ error: "name_missing" }))).toBeUndefined();
  });

  const post = (fields: Record<string, string>) =>
    submit(
      new Request(`http://alpha.portal.test/sign/${ID}/submit`, {
        method: "POST",
        headers: { origin: "http://alpha.portal.test", host: "alpha.portal.test", "content-type": "application/x-www-form-urlencoded" },
        body: new URLSearchParams(fields).toString(),
      }),
      { params: Promise.resolve({ slug: "alpha", id: ID }) },
    );
  const fields = { typed_name: "Dana Whitfeld", consent: "on", consent_version: "v1", document_sha256: "a".repeat(64), intent: "sign" };

  it("keeps the typed name and the tick after a refused signature", async () => {
    seen.sign.mockResolvedValue({ ok: false, status: 422, message: "the typed name is not the signer's name" });
    const answer = await post(fields);
    expect(answer.headers.get("location")).toBe(`/sign/${ID}?error=name_mismatch`);
    const cookie = answer.headers.get("set-cookie") ?? "";
    expect(cookie).toContain(`Path=/sign/${ID}; Max-Age=120; HttpOnly; SameSite=Lax`);
    // what next/headers hands the page is the decoded value
    seen.draft = decodeURIComponent(/sign_draft=([^;]*)/.exec(cookie)?.[1] ?? "");
    seen.open.mockResolvedValue(request("pending"));
    const html = await sign({ error: "name_mismatch" });
    expect(html).toContain('value="Dana Whitfeld"');
    expect(html).toContain('checked=""');
    // a later visit with nothing wrong starts empty
    expect(await sign()).not.toContain("Dana Whitfeld");
  });

  it("forgets what was typed once the signature is taken", async () => {
    seen.sign.mockResolvedValue({ ok: true, value: { replayed: false } });
    const answer = await post(fields);
    expect(answer.headers.get("location")).toBe(`/sign/${ID}?done=signed`);
    expect(answer.headers.get("set-cookie")).toContain("sign_draft=; Path=/sign/" + ID + "; Max-Age=0");
  });
});
