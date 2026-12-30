/** The key a portal request carries, checked against the portal it arrived on. */
import { cookies } from "next/headers";
import { PORTAL_COOKIE, authorizePortal, type PortalAccess } from "@/lib/portal";
import { getDb } from "@/lib/server/db";

export type PortalKey = { key: string; access: PortalAccess };

/** A request with no cookie is refused without a lookup; a database that fails is 503, which says nothing about the key. */
export async function portalKey(slug: string): Promise<PortalKey> {
  const key = (await cookies()).get(PORTAL_COOKIE)?.value ?? "";
  if (!key) return { key, access: { ok: false, status: 401, message: "no key" } };
  try {
    return { key, access: await authorizePortal(await getDb(), slug, key) };
  } catch {
    return { key, access: { ok: false, status: 503, message: "the key could not be checked" } };
  }
}
