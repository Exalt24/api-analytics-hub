import { cookies } from "next/headers";
import { PORTAL_COOKIE, authorizePortal } from "@/lib/portal";
import { REASON_MAX, SIGN_FORM_MAX_BYTES, declineRequest, isRequestId, isSameOrigin, readSignForm, seeOther, signDraftCookie, signErrorCode, signRequest, type SignDraft } from "@/lib/esign";
import { getDb } from "@/lib/server/db";

/**
 * Sign or decline one request: the page's form posts here, with `intent` set by the button pressed.
 *
 * A PLAIN FORM POST AND A 303, NOT A SERVER ACTION. The portal lives behind a rewrite by host (proxy.ts). A server action that redirects renders the target itself without the
 * browser's Host header, so the rewrite does not apply and the browser is shown the ordinary dashboard until the page is reloaded (found by driving the built portal in
 * web/scripts/esign-e2e.mjs). A 303 with a relative address makes the browser fetch the next page itself, on the portal's own host. It also works with scripts off.
 *
 * The portal key is checked against the host's tenant again here, a post from another origin is refused, and the backend is the one that enforces the rules: its refusal is
 * carried to the page as a fixed code, with what was typed, and a retry after a lost answer comes back as the first result.
 */
export async function POST(request: Request, { params }: { params: Promise<{ slug: string; id: string }> }): Promise<Response> {
  const { slug, id } = await params;
  if (!isRequestId(id)) return seeOther("/");
  if (!isSameOrigin(request.headers.get("origin"), request.headers.get("host"))) return new Response(null, { status: 403 });
  // the form is a name, a tick and two hashes: anything far larger is not it, and is refused before it is read
  if (Number(request.headers.get("content-length") ?? 0) > SIGN_FORM_MAX_BYTES) return new Response(null, { status: 413 });
  // the page posts a form; anything that cannot be read as one did not come from it
  const form = await request.formData().catch(() => null);
  if (!form) return new Response(null, { status: 400 });

  const key = (await cookies()).get(PORTAL_COOKIE)?.value ?? "";
  let allowed = false;
  // the check itself failed, which says nothing about the key
  let unchecked = false;
  try {
    if (key !== "") {
      const access = await authorizePortal(await getDb(), slug, key);
      allowed = access.ok;
      unchecked = !access.ok && access.status === 503;
    }
  } catch {
    unchecked = true;
  }

  const back = (params: Record<string, string>, draft: SignDraft | null = null) => {
    const response = seeOther(`/sign/${id}?${new URLSearchParams(params)}`);
    response.headers.append("Set-Cookie", signDraftCookie(id, draft));
    return response;
  };
  const caller = { userAgent: request.headers.get("user-agent"), forwardedFor: request.headers.get("x-forwarded-for") };
  const declining = form.get("intent") === "decline";
  const reason = String(form.get("reason") ?? "").trim().slice(0, REASON_MAX);
  const draft = { name: String(form.get("typed_name") ?? ""), agreed: form.get("consent") === "on", ...(declining ? { reason } : {}) };
  // signed out, or the key no longer opens this portal: nothing was recorded, and that is said where the person signs in again, which leads back here with what was typed
  if (!allowed && !unchecked) {
    const response = seeOther(`/?error=${declining ? "4" : "3"}&next=${encodeURIComponent(`/sign/${id}`)}`);
    response.headers.append("Set-Cookie", signDraftCookie(id, { ...draft, unsent: true }));
    return response;
  }
  const refused = (status: number, message: string) => {
    const error = signErrorCode(status, message);
    return back({ error }, { ...draft, ...(error === "unreachable" ? { unsent: true } : {}) });
  };
  if (unchecked) return refused(503, "");
  if (declining) {
    const result = await declineRequest(key, id, caller, fetch, reason);
    return result.ok ? back({ done: "declined" }) : refused(result.status, result.message);
  }
  const read = readSignForm(form);
  if (!read.ok) return refused(422, read.message);
  const result = await signRequest(key, id, read.form, caller);
  return result.ok ? back({ done: result.value.replayed ? "again" : "signed" }) : refused(result.status, result.message);
}
