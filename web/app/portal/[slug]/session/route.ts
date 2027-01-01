import { cleanKey } from "@/lib/clean-key";
import { PORTAL_KEY_MAX, authorizePortal, portalCookie } from "@/lib/portal";
import { isSameOrigin, seeOther, signInNext } from "@/lib/esign";
import { getDb } from "@/lib/server/db";

/** The sign in form is a key and nothing else: anything far larger is not it. */
const SESSION_FORM_MAX_BYTES = 2_000;

/**
 * Sign in to one client's portal, or out of it: the portal's forms post here.
 *
 * A PLAIN FORM POST AND A 303, NOT A SERVER ACTION, for the reason ../sign/[id]/submit/route.ts gives: a server action that redirects renders its target without the
 * browser's Host header, so the proxy's rewrite does not apply and the client is shown the agency's dashboard. It also works with scripts off.
 *
 * The cookie holds the key and is HOST ONLY (no Domain attribute), so the browser never sends Alpha's key to Bravo's subdomain. The page checks the key against the
 * tenant of the host again on every load, so the cookie alone proves nothing.
 */
export async function POST(request: Request, { params }: { params: Promise<{ slug: string }> }): Promise<Response> {
  const { slug } = await params;
  if (!isSameOrigin(request.headers.get("origin"), request.headers.get("host"))) return new Response(null, { status: 403 });
  if (Number(request.headers.get("content-length") ?? 0) > SESSION_FORM_MAX_BYTES) return new Response(null, { status: 413 });
  // the portal's pages post a form; anything that cannot be read as one did not come from them
  const form = await request.formData().catch(() => null);
  if (!form) return new Response(null, { status: 400 });

  // the page the person was sent from, so that a signing link leads to its document after signing in
  const next = signInNext(form.get("next"));
  const withCookie = (key: string | null) => {
    const response = seeOther((key && next) || "/");
    response.headers.append("Set-Cookie", portalCookie(key));
    return response;
  };
  if (form.get("intent") === "signout") return withCookie(null);

  const key = cleanKey(String(form.get("key") ?? ""));
  // 1: the key does not open this portal. 2: the key could not be checked, which says nothing about it.
  let error: "" | "1" | "2" = "1";
  try {
    // an over long value is refused before it is hashed or looked up
    if (key.length <= PORTAL_KEY_MAX) {
      const access = await authorizePortal(await getDb(), slug, key);
      error = access.ok ? "" : access.status === 503 ? "2" : "1";
    }
  } catch {
    error = "2";
  }
  return error ? seeOther(`/?error=${error}${next ? `&next=${encodeURIComponent(next)}` : ""}`) : withCookie(key);
}
