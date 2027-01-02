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
import { GET as certificate } from "@/app/portal/[slug]/sign/[id]/certificate/route";
import { GET as document } from "@/app/portal/[slug]/sign/[id]/document/route";
import { POST as session } from "@/app/portal/[slug]/session/route";

const seen = vi.hoisted(() => ({ key: "", draft: "", signing: vi.fn(), open: vi.fn(), access: vi.fn(), sign: vi.fn(), summary: vi.fn(), month: vi.fn(), document: vi.fn(), certificate: vi.fn(), search: vi.fn() }));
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
  readPortalSummary: seen.summary,
  readPortalMonth: seen.month,
  readPortalSearch: seen.search,
}));
vi.mock("@/lib/esign", async (original) => ({
  ...(await original<object>()),
  listSigningRequests: seen.signing,
  openSigningRequest: seen.open,
  signRequest: seen.sign,
  fetchDocument: seen.document,
  fetchCertificate: seen.certificate,
}));

const ID = "00000000-0000-4000-8000-000000000001";
const home = async (error?: string, month?: string) =>
  renderToStaticMarkup(await PortalPage({ params: Promise.resolve({ slug: "alpha" }), searchParams: Promise.resolve({ ...(error ? { error } : {}), ...(month ? { month } : {}) }) }));
const row = (metricKey: string, label: string, total: bigint, currency: string | null = null) => ({ metricKey, label, unit: currency ? ("minor_currency" as const) : ("count" as const), currency, total, daysWithData: 3 });
const REPORT = {
  tenantName: "Alpha Outfitters",
  month: "2026-10",
  daily: [],
  totals: [row("gross_sales", "Gross sales", 250_000n, "USD"), row("orders", "Orders", 50n)],
  comparison: { against: "September 2026", current: [row("gross_sales", "Gross sales", 250_000n, "USD"), row("orders", "Orders", 50n)], previous: [row("gross_sales", "Gross sales", 200_000n, "USD"), row("orders", "Orders", 50n)] },
};
const sign = async (query: { error?: string; done?: string } = {}) => renderToStaticMarkup(await SignPage({ params: Promise.resolve({ slug: "alpha", id: ID }), searchParams: Promise.resolve(query) }));
const CHECK_LATER = "The key could not be checked just now.";

beforeEach(() => {
  seen.key = "aah_portal_test_key";
  seen.draft = "";
  seen.access.mockReset().mockResolvedValue({ ok: true, tenant: { id: "t1", name: "Alpha Outfitters" }, principal: { role: "viewer" } });
  seen.sign.mockReset();
  seen.signing.mockReset().mockResolvedValue({ ok: true, value: [] });
  seen.open.mockReset();
  seen.summary.mockReset().mockResolvedValue({ months: ["2026-10", "2026-09"], latestDay: "2026-10-03" });
  seen.month.mockReset().mockImplementation(async (_db, _tenant, month) => ({ ...REPORT, month }));
  seen.document.mockReset();
  seen.certificate.mockReset();
  seen.search.mockReset().mockResolvedValue({ top: [], like: [] });
});

describe("what people searched to find the client", () => {
  it("is left out until a property has been synced", async () => {
    expect(await home()).not.toContain("What people searched to find you");
  });

  it("lists the most clicked, and the ones like what was typed", async () => {
    seen.search.mockResolvedValue({ top: [{ query: "roof repair near me", clicks: 9, impressions: 100 }], like: ["roof repair cost"] });
    const html = await home();
    expect(html).toContain("What people searched to find you");
    expect(html).toContain("roof repair near me");
    expect(html).toContain("9 clicks from 100 showings");
    expect(html).toContain("roof repair cost");
  });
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

  it("offers a key with downloads off neither a signature nor a refusal, since it cannot read the document", async () => {
    seen.access.mockResolvedValue({ ok: true, tenant: { id: "t1", name: "Alpha Outfitters" }, principal: { role: "viewer", downloads: false } });
    const html = await sign();
    expect(html).toContain("This key cannot open the document, so it cannot sign or decline it.");
    expect(html).not.toContain('value="decline"');
    expect(html).not.toContain('value="sign"');
  });
});

describe("what the sign page takes from its address", () => {
  const request = (status: string) => ({
    ok: true,
    value: { id: ID, document_name: "Service terms", signer_name: "Dana Whitfield", status, expires_at: "2026-12-01T09:30:00+00:00", document_sha256: "a".repeat(64), document_bytes: 1200, consent_version: "v1", consent_text: "I consent.", signature: null },
  });
  const alert = (html: string) => /role="alert"[^>]*>([^<]*)</.exec(html)?.[1];
  const notice = (html: string) => /class="ok-note"[^>]*>([^<]*)</.exec(html)?.[1];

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

  it("says a signature pressed after signing out was not recorded, and leads back to the document", async () => {
    seen.key = "";
    for (const [intent, code, words] of [["sign", "3", "Your signature was not recorded."], ["decline", "4", "Your answer was not recorded."]]) {
      const answer = await post({ ...fields, intent: intent as string });
      expect(answer.headers.get("location")).toBe(`/?error=${code}&next=${encodeURIComponent(`/sign/${ID}`)}`);
      const html = renderToStaticMarkup(await PortalPage({ params: Promise.resolve({ slug: "alpha" }), searchParams: Promise.resolve({ error: code, next: `/sign/${ID}` }) }));
      expect(html).toContain(words);
      expect(html).toContain(`name="next" value="/sign/${ID}"`);
    }
    expect(seen.sign).not.toHaveBeenCalled();
  });

  it("says the service could not be reached, and keeps what was typed, when the key check itself fails", async () => {
    seen.access.mockRejectedValue(new Error("database down"));
    const answer = await post(fields);
    expect(answer.headers.get("location")).toBe(`/sign/${ID}?error=unreachable`);
    expect(answer.headers.get("set-cookie")).toContain("Dana");
  });

  it("keeps the reason, the name and the tick of a decline that could not be sent, with Decline still open", async () => {
    const reason = "The price on page 2 is not what we agreed.";
    for (const failure of ["the signing service", "the key check"]) {
      if (failure === "the signing service") vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new Error("ECONNREFUSED")));
      else seen.access.mockRejectedValueOnce(new Error("database down"));
      const answer = await post({ ...fields, intent: "decline", reason });
      vi.unstubAllGlobals();
      expect(answer.headers.get("location"), failure).toBe(`/sign/${ID}?error=unreachable`);
      const cookie = answer.headers.get("set-cookie") ?? "";
      expect(Number(/Max-Age=(\d+)/.exec(cookie)?.[1])).toBeGreaterThanOrEqual(600);
      seen.draft = decodeURIComponent(/sign_draft=([^;]*)/.exec(cookie)?.[1] ?? "");
      seen.open.mockResolvedValue(request("pending"));
      // with the refusal on screen, and again on "Try again" or Back, whose address carries no error
      for (const html of [await sign({ error: "unreachable" }), await sign()]) {
        expect(html).toContain(`>${reason}</textarea>`);
        expect(html).toContain('value="Dana Whitfeld"');
        expect(html).toContain('checked=""');
        expect(html).toContain('<details class="ask" open="">');
      }
    }
  });

  it("keeps a long reason in any script inside what a browser stores for one cookie", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new Error("ECONNREFUSED")));
    const reason = "价".repeat(500);
    const answer = await post({ ...fields, typed_name: "名".repeat(200), intent: "decline", reason });
    vi.unstubAllGlobals();
    const cookie = answer.headers.get("set-cookie") ?? "";
    expect(cookie.length).toBeLessThan(4096);
    seen.draft = decodeURIComponent(/sign_draft=([^;]*)/.exec(cookie)?.[1] ?? "");
    seen.open.mockResolvedValue(request("pending"));
    expect(await sign()).toContain(`>${reason}</textarea>`);
  });

  it("forgets what was typed once the signature is taken", async () => {
    seen.sign.mockResolvedValue({ ok: true, value: { replayed: false } });
    const answer = await post(fields);
    expect(answer.headers.get("location")).toBe(`/sign/${ID}?done=signed`);
    expect(answer.headers.get("set-cookie")).toContain("sign_draft=; Path=/sign/" + ID + "; Max-Age=0");
  });
});

describe("what a client is told first", () => {
  const request = { id: ID, document_name: "Service terms", signer_name: "Dana Whitfield", status: "pending", expires_at: "2026-12-01T09:30:00+00:00", document_sha256: "a".repeat(64), document_bytes: 12, consent_version: "v1", consent_text: "I consent.", signature: null };

  it("that a document is waiting, above every figure", async () => {
    seen.signing.mockResolvedValue({ ok: true, value: [{ id: "b", document_name: "New terms", status: "pending" }] });
    const html = await home();
    expect(html).toContain('<a href="#waiting">1 document is waiting for your signature</a>');
    expect(html.indexOf('href="#waiting"')).toBeLessThan(html.indexOf("Your figures"));
    expect(html).toContain('id="waiting"');
    seen.signing.mockResolvedValue({ ok: true, value: [] });
    expect(await home()).not.toContain('href="#waiting"');
  });

  it("that today's row is not a whole day, and that the month shown is only part of one", async () => {
    const today = new Date().toISOString().slice(0, 10);
    seen.summary.mockResolvedValue({ months: [today.slice(0, 7)], latestDay: today });
    seen.month.mockResolvedValue({ ...REPORT, month: today.slice(0, 7), daily: [{ date: today, metricKey: "orders", label: "Orders", unit: "count", currency: null, value: 13n }], partial: "2 to 30 September only: the stored figures begin on 2 September 2026" });
    const html = (await home()).replaceAll("<!-- -->", "");
    expect(html).toContain(`<th scope="row">${today}<span class="muted so-far"> today, so far</span></th>`);
    expect(html).toContain("This month holds 2 to 30 September only: the stored figures begin on 2 September 2026.");
  });

  it("who is asking them to sign, with the document itself on the page", async () => {
    seen.open.mockResolvedValue({ ok: true, value: request });
    seen.document.mockResolvedValue({ ok: true, res: new Response("Clause 1. <b>The terms.</b>\n") });
    vi.stubEnv("AGENCY_NAME", "Northwind Agency");
    const html = (await sign()).replaceAll("<!-- -->", "");
    expect(html).toContain("Sent by Northwind Agency, who asks you to sign it.");
    expect(html).toContain("&quot;the firm&quot; means Northwind Agency.");
    expect(html).toContain("Clause 1. &lt;b&gt;The terms.&lt;/b&gt;");
    vi.unstubAllEnvs();
    seen.document.mockResolvedValue({ ok: true, res: new Response("%PDF-1.7 pages") });
    const pdf = await sign();
    expect(pdf).toContain(`data="/sign/${ID}/document?view=1"`);
    expect(pdf).toContain("Sent by your agency");
    seen.document.mockResolvedValue({ ok: false, status: 503 });
    expect(await sign()).toContain("The document could not be shown just now. Download it and read it before you sign.");
  });

  it("opens only a PDF in the browser; anything else asked for that way is still a download", async () => {
    const open = async (body: string, query = "?view=1") => {
      seen.document.mockResolvedValue({ ok: true, res: new Response(body, { headers: { "content-disposition": 'attachment; filename="terms.pdf"' } }) });
      const res = await document(new Request(`http://alpha.portal.test/sign/${ID}/document${query}`), { params: Promise.resolve({ slug: "alpha", id: ID }) });
      return [res.headers.get("content-type"), res.headers.get("content-disposition"), await res.text()];
    };
    expect(await open("%PDF-1.7 pages")).toEqual(["application/pdf", 'inline; filename="terms.pdf"', "%PDF-1.7 pages"]);
    expect(await open("<script>alert(1)</script>")).toEqual(["application/octet-stream", 'attachment; filename="terms.pdf"', "<script>alert(1)</script>"]);
    expect((await open("%PDF-1.7 pages", ""))[0]).toBe("application/octet-stream");
  });
});

describe("the figures on the portal", () => {
  it("shows the month's totals with how each moved, and the three downloads", async () => {
    const html = (await home()).replaceAll("<!-- -->", "");
    for (const text of ["Orders", "50", "Gross sales", "$2,500.00", "Avg order value", "$50.00", "Up 25%", "No change", "Each change is against September 2026."]) expect(html, text).toContain(text);
    for (const format of ["pdf", "csv", "xlsx"]) expect(html).toContain(`href="/report?month=2026-10&amp;format=${format}"`);
    expect(html).not.toContain("stored figures,");
  });

  it("says what changes are against, and that a bar is an outline, only where a change and a chart are shown", async () => {
    const today = new Date().toISOString().slice(0, 10);
    const nothing = [row("ad_spend", "Ad spend", 0n)];
    seen.summary.mockResolvedValue({ months: [today.slice(0, 7)], latestDay: today });
    seen.month.mockResolvedValue({
      ...REPORT,
      month: today.slice(0, 7),
      daily: [{ date: today, metricKey: "ad_spend", label: "Ad spend", unit: "count", currency: null, value: 13n }],
      totals: [row("ad_spend", "Ad spend", 13n)],
      comparison: { current: [row("ad_spend", "Ad spend", 13n)], previous: nothing, against: "the first day of last month", days: "1 January", why: "today" },
      unfinished: { partialDay: today },
    });
    const html = (await home()).replaceAll("<!-- -->", "");
    expect(html).not.toContain("Each change is against");
    expect(html).not.toContain("It is the change for");
    expect(html).not.toContain("bar is an outline");
  });

  it("marks the total as not read in full only when a day before today was not", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-11-20T12:00:00Z"));
    try {
      const day = (date: string) => ({ date, metricKey: "orders", label: "Orders", unit: "count" as const, currency: null, value: 3n });
      const marks = async (unreadFrom: string) => {
        seen.summary.mockResolvedValue({ months: ["2026-11"], latestDay: "2026-11-19" });
        seen.month.mockResolvedValue({ ...REPORT, month: "2026-11", daily: [day("2026-11-19"), day("2026-11-20")], totals: [row("orders", "Orders", 6n)], comparison: undefined, unreadFrom });
        const html = (await home()).replaceAll("<!-- -->", "");
        return [...html.matchAll(/<th scope="row">([^<]+)(?:<span[^>]*>([^<]*)<\/span>)?/g)].map((m) => `${m[1]}${m[2] ?? ""}`);
      };
      expect(await marks("2026-11-20")).toEqual(["2026-11-19", "2026-11-20 today, so far", "Total"]);
      expect(await marks("2026-11-19")).toEqual(["2026-11-19 not read in full", "2026-11-20 today, so far", "Total not read in full"]);
    } finally {
      vi.useRealTimers();
    }
  });
  it("shows the month asked for when there are figures for it, and the newest otherwise", async () => {
    await home(undefined, "2026-09");
    expect(seen.month.mock.lastCall?.[2]).toBe("2026-09");
    await home(undefined, "1999-01");
    expect(seen.month.mock.lastCall?.[2]).toBe("2026-10");
  });

  it("says so when nothing is stored yet, and reads no month", async () => {
    seen.summary.mockResolvedValue({ months: [], latestDay: null });
    expect(await home()).toContain("No figures are stored yet.");
    expect(seen.month).not.toHaveBeenCalled();
  });

  it("dates each signing request: sent, then due, signed or expired", async () => {
    const at = { created_at: "2026-10-01T08:00:00.000000Z", expires_at: "2026-10-04T08:00:00.000000Z" };
    seen.signing.mockResolvedValue({
      ok: true,
      value: [
        { id: "a", document_name: "Terms", status: "pending", ...at },
        { id: "b", document_name: "Lease", status: "signed", signed_at: "2026-10-02T09:30:00.000000Z", ...at },
        { id: "c", document_name: "Quote", status: "expired", ...at },
      ],
    });
    const html = (await home()).replaceAll("<!-- -->", "");
    expect(html).toContain("Sent 2026-10-01 08:00 UTC. Due 2026-10-04 08:00 UTC.");
    expect(html).toContain("Signed 2026-10-02 09:30 UTC.");
    expect(html).toContain("Expired 2026-10-04 08:00 UTC.");
  });
});

/**
 * Signing in and out are plain form posts answered with 303. A server action's redirect drew the agency's dashboard on the client's portal, so the forms post to
 * a route handler instead.
 */
describe("signing in and out of a portal", () => {
  const post = (fields: Record<string, string>, origin = "http://alpha.portal.test") =>
    session(
      new Request("http://alpha.portal.test/session", { method: "POST", headers: { origin, host: "alpha.portal.test", "content-type": "application/x-www-form-urlencoded" }, body: new URLSearchParams(fields).toString() }),
      { params: Promise.resolve({ slug: "alpha" }) },
    );

  it("posts both forms to the portal's own route, not to a server action", async () => {
    const form = /<form[^>]*action="\/session"[^>]*>/;
    seen.key = "";
    expect(form.exec(await home())?.[0]).toContain('method="post"');
    seen.key = "aah_portal_test_key";
    const html = await home();
    expect(form.exec(html)?.[0]).toContain('method="post"');
    expect(html).toContain('name="intent" value="signout"');
  });

  it("sets a host only cookie and sends the browser on with a relative address", async () => {
    const response = await post({ key: " aah_portal_test_key " });
    expect([response.status, response.headers.get("location")]).toEqual([303, "/"]);
    expect(response.headers.get("set-cookie")).toBe("portal_key=aah_portal_test_key; Path=/; HttpOnly; SameSite=Lax");
  });

  it("answers a wrong key and an unchecked one with their own codes and no cookie", async () => {
    seen.access.mockResolvedValue({ ok: false, status: 401 });
    const wrong = await post({ key: "aah_wrong_key_0000" });
    expect([wrong.headers.get("location"), wrong.headers.get("set-cookie")]).toEqual(["/?error=1", null]);
    seen.access.mockResolvedValue({ ok: false, status: 503 });
    expect((await post({ key: "aah_wrong_key_0000" })).headers.get("location")).toBe("/?error=2");
  });

  it("puts a refused person back in the key box, with the reason tied to it", async () => {
    seen.key = "";
    const html = await home("1");
    const input = /<input[^>]*name="key"[^>]*>/.exec(html)?.[0] ?? "";
    expect(input.toLowerCase()).toContain("autofocus");
    expect(input).toContain('aria-invalid="true"');
    expect(input).toContain('aria-describedby="key-problem"');
  });

  it("forgets the key on sign out, and takes no post from another site", async () => {
    const out = await post({ intent: "signout" });
    expect([out.headers.get("location"), out.headers.get("set-cookie")]).toEqual(["/", "portal_key=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"]);
    expect((await post({ intent: "signout" }, "https://evil.test")).status).toBe(403);
  });
});

describe("a signing service that is down", () => {
  const params = { params: Promise.resolve({ slug: "alpha", id: ID }) };
  const get = (route: typeof document, path: string) => route(new Request(`http://alpha.portal.test${path}`), params);

  it("is not shown as a request that does not exist, and offers to try again", async () => {
    for (const status of [0, 500, 503]) {
      seen.open.mockResolvedValue({ ok: false, status, message: "The signing service could not be reached. Try again in a moment." });
      const html = await sign();
      expect(html, String(status)).toContain("The signing service could not be reached.");
      expect(html).not.toContain("was not found");
      expect(html).toContain(`href="/sign/${ID}">Try again</a>`);
    }
    seen.open.mockResolvedValue({ ok: false, status: 404, message: "That signing request was not found." });
    const gone = await sign();
    expect(gone).toContain("That signing request was not found.");
    expect(gone).not.toContain("Try again");
  });

  it("answers the document link with a page that says so, and keeps the empty 404 for a request that is not there", async () => {
    for (const status of [0, 500, 503]) {
      seen.document.mockResolvedValue({ ok: false, status });
      const answer = await get(document, `/sign/${ID}/document`);
      expect(answer.status).toBe(503);
      const body = await answer.text();
      expect(body).toContain("The document could not be fetched just now.");
      expect(body).toContain(`href="/sign/${ID}/document"`);
    }
    seen.document.mockResolvedValue({ ok: false, status: 404 });
    const missing = await get(document, `/sign/${ID}/document`);
    expect([missing.status, await missing.text()]).toEqual([404, ""]);
  });

  it("gives the signer the certificate of a signed request as a file", async () => {
    seen.certificate.mockResolvedValue({ ok: true, res: new Response("SIGNATURE CERTIFICATE", { status: 200 }) });
    const answer = await get(certificate, `/sign/${ID}/certificate`);
    expect(answer.headers.get("content-disposition")).toBe(`attachment; filename="certificate-${ID}.txt"`);
    expect(await answer.text()).toBe("SIGNATURE CERTIFICATE");
    expect(seen.certificate.mock.lastCall?.slice(0, 3)).toEqual(["aah_portal_test_key", ID, "text"]);
    // the name the server gave it goes on to the signer's download
    seen.certificate.mockResolvedValue({ ok: true, res: new Response("SIGNATURE CERTIFICATE", { headers: { "content-disposition": 'attachment; filename="certificate-Retainer-Ana-Reyes.txt"' } }) });
    expect((await get(certificate, `/sign/${ID}/certificate`)).headers.get("content-disposition")).toBe('attachment; filename="certificate-Retainer-Ana-Reyes.txt"');
    seen.certificate.mockResolvedValue({ ok: false, status: 409 });
    expect((await get(certificate, `/sign/${ID}/certificate`)).status).toBe(409);
  });

  it("tells a person whose session ended to sign in, on the document link and on the certificate's, with the way back to the document", async () => {
    for (const ended of ["no cookie", "a key that no longer works"]) {
      seen.key = ended === "no cookie" ? "" : "aah_revoked_key";
      if (ended !== "no cookie") seen.access.mockResolvedValue({ ok: false, status: 401, message: "revoked" });
      for (const [route, path] of [[document, `/sign/${ID}/document`], [document, `/sign/${ID}/document?view=1`], [certificate, `/sign/${ID}/certificate`], [certificate, `/sign/${ID}/certificate?format=json`]] as const) {
        const answer = await get(route, path);
        expect(answer.status, `${ended} ${path}`).toBe(401);
        const body = await answer.text();
        expect(body).toContain("Sign in with your viewer key first.");
        expect(body).toContain(`<a href="/?next=%2Fsign%2F${ID}">Sign in</a>`);
      }
    }
    expect(seen.document).not.toHaveBeenCalled();
    expect(seen.certificate).not.toHaveBeenCalled();
  });
});

describe("after a signature is posted", () => {
  const pending = { ok: true, value: { id: ID, document_name: "Service terms", signer_name: "Dana Whitfield", status: "pending", expires_at: "2026-12-01T09:30:00+00:00", document_sha256: "a".repeat(64), document_bytes: 1200, consent_version: "v1", consent_text: "I consent.", signature: null } };
  const input = (html: string, name: string) => new RegExp(`<input[^>]*name="${name}"[^>]*>`).exec(html)?.[0] ?? "";

  it("puts a refused signer in the box at fault, with the reason tied to it", async () => {
    seen.open.mockResolvedValue(pending);
    const name = await sign({ error: "name_mismatch" });
    for (const [html, field, other] of [[name, "typed_name", "consent"], [await sign({ error: "consent_missing" }), "consent", "typed_name"]]) {
      expect(input(html, field).toLowerCase()).toContain("autofocus");
      expect(input(html, field)).toContain('aria-invalid="true"');
      expect(input(html, field)).toContain('aria-describedby="sign-problem"');
      expect(input(html, other)).not.toContain("aria-invalid");
    }
    expect(input(await sign(), "typed_name").toLowerCase()).not.toContain("autofocus");
  });

  it("puts a signer on the sentence that says it is done, and offers their copies", async () => {
    seen.open.mockResolvedValue({ ok: true, value: { ...pending.value, status: "signed", signature: { id: "s1", signed_at: "2026-10-02T09:30:00+00:00", signature_hash: "h", signer_name_typed: "Dana Whitfield" } } });
    const html = await sign({ done: "signed" });
    expect((/<p class="ok-note"[^>]*>/.exec(html)?.[0] ?? "").toLowerCase()).toContain("autofocus");
    expect(html).toContain(`href="/sign/${ID}/certificate"`);
    expect(html).toContain(`href="/sign/${ID}/certificate?format=json"`);
  });
});

describe("what a client runs into", () => {
  const day = (date: string, metricKey: string, value: bigint, currency: string | null = null) => ({ date, metricKey, label: metricKey === "orders" ? "Orders" : "Gross sales", unit: currency ? "minor_currency" : "count", currency, value });

  it("sees the figures by day as a chart and a table, not only as a download", async () => {
    seen.month.mockResolvedValue({ ...REPORT, daily: [day("2026-10-01", "orders", 20n), day("2026-10-02", "orders", 30n), day("2026-10-01", "gross_sales", 100_000n, "USD")] });
    const html = await home();
    expect(html).toContain('aria-label="Orders by day.');
    expect(html).toContain('aria-label="Gross sales by day.');
    expect(html).toContain('<th scope="row">2026-10-02</th>');
    expect(html).toContain('<th scope="row">Total</th>');
  });

  it("finds what waits for a signature apart from what is finished, with the date it was answered", async () => {
    const request = { document_sha256: "x", signer_name: "Ana", created_at: "2026-10-01T00:00:00Z", expires_at: "2026-10-04T00:00:00Z" };
    seen.signing.mockResolvedValue({ ok: true, value: [{ ...request, id: "a", document_name: "No.pdf", status: "declined", declined_at: "2026-10-02T00:00:00Z" }, { ...request, id: "b", document_name: "Open.pdf", status: "pending" }] });
    const html = await home();
    const [waiting, finished] = [html.indexOf("Waiting for your signature"), html.indexOf("Finished")];
    expect(waiting).toBeGreaterThan(-1);
    expect(html.indexOf("Open.pdf")).toBeGreaterThan(waiting);
    expect(html.indexOf("Open.pdf")).toBeLessThan(finished);
    expect(html.indexOf("No.pdf")).toBeGreaterThan(finished);
    expect(html).toMatch(/Declined 2026-10-02/);
  });

  it("numbers a name that a waiting and a finished document share, so their links are not the same words", async () => {
    const request = { document_sha256: "x", signer_name: "Ana", created_at: "2026-10-01T00:00:00Z", expires_at: "2026-10-04T00:00:00Z", document_name: "contract.txt" };
    seen.signing.mockResolvedValue({ ok: true, value: [{ ...request, id: "a", status: "declined", declined_at: "2026-10-02T00:00:00Z" }, { ...request, id: "b", status: "pending" }] });
    const names = [...(await home()).matchAll(/href="\/sign\/[ab]">([^<]*)</g)].map((found) => found[1]);
    expect(names).toHaveLength(2);
    expect(new Set(names).size).toBe(2);
  });

  it("returns to the document it was asked for after signing in", async () => {
    seen.key = "";
    expect(await sign()).toContain(`href="/?next=%2Fsign%2F${ID}"`);
    const page = renderToStaticMarkup(await PortalPage({ params: Promise.resolve({ slug: "alpha" }), searchParams: Promise.resolve({ next: `/sign/${ID}` }) }));
    expect(page).toContain(`name="next" value="/sign/${ID}"`);
    const post = async (next: string) => {
      const body = new URLSearchParams({ key: "aah_portal_test_key", next });
      const res = await session(new Request("http://alpha.localhost/session", { method: "POST", body }), { params: Promise.resolve({ slug: "alpha" }) });
      return res.headers.get("location");
    };
    expect(await post(`/sign/${ID}`)).toBe(`/sign/${ID}`);
    expect(await post("//evil.example")).toBe("/");
    seen.access.mockResolvedValue({ ok: false, status: 401, message: "no" });
    expect(await post(`/sign/${ID}`)).toBe(`/?error=1&next=%2Fsign%2F${ID}`);
  });
});

describe("a key pasted out of chat", () => {
  it("signs in without the characters nobody can see, as the dashboard does", async () => {
    seen.access.mockReset();
    seen.access.mockResolvedValue({ ok: true });
    const body = new URLSearchParams({ key: "\u200Baah_portal_test_key\u2060 " });
    const res = await session(new Request("http://alpha.localhost/session", { method: "POST", body }), { params: Promise.resolve({ slug: "alpha" }) });
    expect(seen.access.mock.calls[0][2]).toBe("aah_portal_test_key");
    expect(res.headers.get("set-cookie")).toContain("aah_portal_test_key");
  });
});

describe("a signature pressed with a key that no longer works", () => {
  it.each([
    ["3", "Your signature was not recorded."],
    ["4", "Your answer was not recorded."],
  ])("is told both that it did not count and why", async (code, lost) => {
    seen.access.mockResolvedValue({ ok: false, status: 401, message: "revoked" });
    const html = await home(code);
    expect(html).toContain(`${lost} That key does not open this portal. Paste the whole key your agency sent.`);
    expect(html).toContain('aria-invalid="true"');
  });
});

describe("the state of a request, as the client reads it", () => {
  const request = { id: ID, document_name: "Service terms", signer_name: "Dana Whitfield", status: "pending", created_at: "2026-11-20T09:30:00+00:00", expires_at: "2026-12-01T09:30:00+00:00", document_sha256: "a".repeat(64), document_bytes: 1200, consent_version: "v1", consent_text: "I consent.", signature: null };

  it("is said in words on the list and on the document, never as the stored code", async () => {
    seen.signing.mockResolvedValue({ ok: true, value: [request] });
    seen.open.mockResolvedValue({ ok: true, value: request });
    const list = await home();
    expect(list).toContain("(Waiting for your signature)");
    expect(list).not.toContain("(pending)");
    const page = await sign();
    expect(page).toContain("Status: Waiting for your signature.");
    expect(page).not.toContain("Status: pending");
  });
});

describe("a portal key with limits of its own", () => {
  const limited = (over: object) => seen.access.mockResolvedValue({ ok: true, tenant: { id: "t1", name: "Alpha Outfitters" }, principal: { role: "viewer", downloads: true, reportsFrom: null, ...over } });
  const request = { id: ID, document_name: "Service terms", signer_name: "Dana Whitfield", status: "signed", expires_at: "2026-12-01T09:30:00+00:00", document_sha256: "a".repeat(64), document_bytes: 12, consent_version: "v1", consent_text: "I consent.", signature: { id: "s1", signed_at: "2026-10-02T09:30:00+00:00", signature_hash: "h", signer_name_typed: "Dana Whitfield" } };

  it("is shown only the months from its first on", async () => {
    limited({ reportsFrom: "2026-10" });
    const html = await home(undefined, "2026-09");
    expect(html).not.toContain('value="2026-09"');
    expect(seen.month.mock.lastCall?.[2]).toBe("2026-10");
    limited({ reportsFrom: "2026-11" });
    expect(await home()).toContain("This key sees reports from a later month. Ask your agency.");
  });

  it("is offered no download when downloads are off, on the home page or on a document", async () => {
    limited({ downloads: false });
    const html = await home();
    expect(html).toContain("Downloads are off for this key.");
    expect(html).not.toContain('href="/report?');
    seen.open.mockResolvedValue({ ok: true, value: request });
    const page = await sign();
    expect(page).toContain("Downloads are off for this key.");
    expect(page).not.toContain(`href="/sign/${ID}/document`);
    expect(page).not.toContain(`href="/sign/${ID}/certificate`);
    expect(seen.document).not.toHaveBeenCalled();
    const answer = await document(new Request(`http://alpha.portal.test/sign/${ID}/document`), { params: Promise.resolve({ slug: "alpha", id: ID }) });
    expect(answer.status).toBe(403);
    expect(await answer.text()).toContain("Downloads are off for this key.");
  });

  it("is offered no signature on a document it cannot open, and no refusal of it either", async () => {
    limited({ downloads: false });
    seen.open.mockResolvedValue({ ok: true, value: { ...request, status: "pending", signature: null, expires_at: "2099-01-01T00:00:00+00:00" } });
    const page = await sign();
    expect(page).toContain("This key cannot open the document, so it cannot sign or decline it.");
    expect(page).not.toContain('name="typed_name"');
    expect(page).not.toContain('value="sign"');
    expect(page).not.toContain('value="decline"');
    limited({});
    expect(await sign()).toContain('value="sign"');
  });
});

describe("the portal's daily table", () => {
  it("can say that it scrolls sideways", async () => {
    const page = renderToStaticMarkup(await PortalPage({ params: Promise.resolve({ slug: "alpha" }), searchParams: Promise.resolve({}) }));
    expect(page).toContain("Day by day");
    expect(page).toContain("Scroll the table sideways for more columns.</p><div class=\"table-wrap days\"");
  });
});

describe("a portal search that matches nothing", () => {
  it("says so, and says nothing before a search", async () => {
    seen.search.mockResolvedValue({ top: [{ query: "bread", clicks: 2, impressions: 9 }], like: [] });
    const searched = renderToStaticMarkup(await PortalPage({ params: Promise.resolve({ slug: "alpha" }), searchParams: Promise.resolve({ q: "zzzz nothing" }) }));
    expect(searched).toContain("zzzz nothing.");
    expect(await home()).not.toContain("Nothing like");
  });
});
describe("a request that is closed, and a key that cannot read the document", () => {
  const opened = (status: string) => ({
    ok: true,
    value: { id: ID, document_name: "Terms", signer_name: "Dana Whitfield", status, expires_at: "2099-01-01T00:00:00+00:00", document_sha256: "a".repeat(64), document_bytes: 12, consent_version: "v1", consent_text: "I consent.", signature: null },
  });

  it("asks nothing of the reader of a withdrawn or expired request", async () => {
    for (const status of ["withdrawn", "expired"]) {
      seen.open.mockResolvedValue(opened(status));
      const html = await sign();
      expect(html).toContain("Download it to read it.");
      expect(html).not.toContain("before you sign");
    }
    seen.open.mockResolvedValue(opened("pending"));
    expect(await sign()).toContain("before you sign");
  });
});
