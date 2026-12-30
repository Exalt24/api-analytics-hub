/**
 * The bounds on what the public endpoints read: the preset sync body, the portal's sign-in key and the sign form. Each is refused
 * before any database is opened, so these need none.
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { POST as submitSignature } from "@/app/portal/[slug]/sign/[id]/submit/route";
import { portalSignIn } from "@/app/portal/[slug]/actions";
import { SIGN_FORM_MAX_BYTES, TYPED_NAME_MAX, readSignForm } from "@/lib/esign";
import { PORTAL_KEY_MAX } from "@/lib/portal";
import { MAX_SYNC_BYTES, respond } from "@/lib/replicache/route";

const seen = vi.hoisted(() => ({ getDb: vi.fn(async () => ({})), authorize: vi.fn(async () => ({ ok: true })), redirected: [] as string[], cookie: vi.fn() }));
vi.mock("@/lib/server/db", async (original) => ({ ...(await original<object>()), getDb: seen.getDb }));
vi.mock("@/lib/portal", async (original) => ({ ...(await original<object>()), authorizePortal: seen.authorize }));
vi.mock("next/headers", () => ({ cookies: async () => ({ set: seen.cookie }) }));
// the real redirect throws to end the action, so the stand-in does too
vi.mock("next/navigation", () => ({
  redirect: (to: string) => {
    seen.redirected.push(to);
    throw new Error("redirect");
  },
}));

beforeEach(() => {
  seen.getDb.mockClear();
  seen.authorize.mockClear();
  seen.cookie.mockClear();
  seen.redirected.length = 0;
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
  const signIn = (key: string) => {
    const form = new FormData();
    form.set("key", key);
    return expect(portalSignIn("alpha", form)).rejects.toThrow("redirect");
  };

  it("does not look up a key longer than the field allows", async () => {
    await signIn("k".repeat(PORTAL_KEY_MAX + 1));
    expect(seen.authorize).not.toHaveBeenCalled();
    expect(seen.cookie).not.toHaveBeenCalled();
    expect(seen.redirected).toEqual(["/?error=1"]);
  });

  it("signs in with a key at the bound", async () => {
    await signIn("k".repeat(PORTAL_KEY_MAX));
    expect(seen.cookie).toHaveBeenCalledTimes(1);
    expect(seen.redirected).toEqual(["/"]);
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
