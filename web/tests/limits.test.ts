/**
 * The bounds on what the public endpoints read: the preset sync body, the portal's sign-in key and the sign form. Each is refused
 * before any database is opened, so these need none.
 */
import { NextRequest } from "next/server";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { POST as submitSignature } from "@/app/portal/[slug]/sign/[id]/submit/route";
import { POST as session } from "@/app/portal/[slug]/session/route";
import { SIGN_FORM_MAX_BYTES, TYPED_NAME_MAX, readSignForm } from "@/lib/esign";
import { PORTAL_KEY_MAX } from "@/lib/portal";
import { MAX_SYNC_BYTES, respond } from "@/lib/replicache/route";
import { config, proxy } from "@/proxy";

const seen = vi.hoisted(() => ({ getDb: vi.fn(async () => ({})), authorize: vi.fn(async () => ({ ok: true })) }));
vi.mock("@/lib/server/db", async (original) => ({ ...(await original<object>()), getDb: seen.getDb }));
vi.mock("@/lib/portal", async (original) => ({ ...(await original<object>()), authorizePortal: seen.authorize }));

beforeEach(() => {
  seen.getDb.mockClear();
  seen.authorize.mockClear();
});

describe("the preset sync body", () => {
  const run = vi.fn(async () => ({ status: 200, body: {} }));
  const post = (body: string, headers: Record<string, string> = {}) => new Request("http://x.invalid/api/replicache/push", { method: "POST", body, headers });

  it("is refused when the header says it is too large, or the text is", async () => {
    expect((await respond(post("{}", { "content-length": String(MAX_SYNC_BYTES + 1) }), run)).status).toBe(413);
    expect((await respond(post(JSON.stringify({ x: "y".repeat(MAX_SYNC_BYTES) })), run)).status).toBe(413);
    expect(run).not.toHaveBeenCalled();
    expect(seen.getDb).not.toHaveBeenCalled();
  });

  it("is read when it is within the bound", async () => {
    expect((await respond(post("{}"), run)).status).toBe(200);
    expect(run).toHaveBeenCalledTimes(1);
  });
});

describe("the portal", () => {
  const signIn = async (key: string) => {
    const response = await session(
      new Request("http://alpha.portal.test/session", { method: "POST", headers: { "content-type": "application/x-www-form-urlencoded" }, body: new URLSearchParams({ key }).toString() }),
      { params: Promise.resolve({ slug: "alpha" }) },
    );
    return [response.headers.get("location"), Boolean(response.headers.get("set-cookie"))];
  };

  it("does not look up a key longer than the field allows", async () => {
    expect(await signIn("k".repeat(PORTAL_KEY_MAX + 1))).toEqual(["/?error=1", false]);
    expect(seen.authorize).not.toHaveBeenCalled();
  });

  it("signs in with a key at the bound", async () => {
    expect(await signIn("k".repeat(PORTAL_KEY_MAX))).toEqual(["/", true]);
  });

  it("takes a typed name up to the bound and no further", () => {
    const form = (typed: string) => {
      const data = new FormData();
      for (const [k, v] of Object.entries({ typed_name: typed, consent: "on", consent_version: "v1", document_sha256: "a".repeat(64) })) data.set(k, v);
      return data;
    };
    expect(readSignForm(form("n".repeat(TYPED_NAME_MAX))).ok).toBe(true);
    expect(readSignForm(form("n".repeat(TYPED_NAME_MAX + 1)))).toEqual({ ok: false, message: `Type your name only, up to ${TYPED_NAME_MAX} characters.` });
  });

  it("refuses a sign form that is far too large before reading it", async () => {
    const id = "00000000-0000-4000-8000-000000000001";
    const request = new Request(`http://alpha.localhost/sign/${id}/submit`, {
      method: "POST",
      headers: { origin: "http://alpha.localhost", host: "alpha.localhost", "content-length": String(SIGN_FORM_MAX_BYTES + 1) },
    });
    const response = await submitSignature(request as never, { params: Promise.resolve({ slug: "alpha", id }) });
    expect(response.status).toBe(413);
    expect(seen.getDb).not.toHaveBeenCalled();
  });
});

describe("a post that is not a form, which no browser sends from the portal's pages", () => {
  const id = "00000000-0000-4000-8000-000000000001";
  const post = (path: string, type: string) =>
    new Request(`http://alpha.localhost${path}`, { method: "POST", headers: { origin: "http://alpha.localhost", host: "alpha.localhost", "content-type": type }, body: "--x" });

  it.each(["application/json", "text/plain", "multipart/form-data", "multipart/form-data; boundary=x"])("is answered as a bad request and never a 500: %s", async (type) => {
    expect((await session(post("/session", type), { params: Promise.resolve({ slug: "alpha" }) })).status).toBe(400);
    expect((await submitSignature(post(`/sign/${id}/submit`, type), { params: Promise.resolve({ slug: "alpha", id }) })).status).toBe(400);
  });
});

describe("an address with a broken percent code", () => {
  it.each([
    ["alpha.portal.test", "/sign/%ED%A0%80"],
    ["alpha.portal.test", "/sign/%FF/document"],
    ["hub.test", "/api/calls/%FF"],
  ])("is not found on %s%s, where the framework would answer 500", (host, path) => {
    expect(proxy(new NextRequest(`http://${host}${path}`, { headers: { host } })).status).toBe(404);
  });

  it("leaves a well formed call alone", () => {
    const passed = proxy(new NextRequest("http://hub.test/api/calls/account", { headers: { host: "hub.test" } }));
    expect([passed.status, passed.headers.get("x-middleware-next")]).toEqual([200, "1"]);
  });

  it("is looked at for the calls too", () => {
    expect(config.matcher).toContain("/api/calls/:name*");
  });
});
