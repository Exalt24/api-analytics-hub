"use server";

/**
 * Sign in to one client's portal. The cookie holds the key and is HOST ONLY (no Domain
 * attribute), so the browser never sends Alpha's key to Bravo's subdomain. The page checks the
 * key against the tenant of the host again on every load, so the cookie alone proves nothing.
 */
import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import { PORTAL_COOKIE, PORTAL_KEY_MAX, authorizePortal } from "@/lib/portal";
import { getDb } from "@/lib/server/db";

export async function portalSignIn(slug: string, formData: FormData): Promise<void> {
  const key = String(formData.get("key") ?? "").trim();
  // 1: the key does not open this portal. 2: the key could not be checked, which says nothing about it.
  let error: "" | "1" | "2" = "1";
  try {
    // an over long value is refused before it is hashed or looked up
    if (key.length <= PORTAL_KEY_MAX) {
      const access = await authorizePortal(await getDb(), String(slug), key);
      error = access.ok ? "" : access.status === 503 ? "2" : "1";
    }
  } catch {
    error = "2";
  }
  if (error) redirect(`/?${new URLSearchParams({ error })}`);
  (await cookies()).set(PORTAL_COOKIE, key, {
    httpOnly: true,
    sameSite: "lax",
    secure: process.env.NODE_ENV === "production",
    path: "/",
  });
  redirect("/");
}

export async function portalSignOut(): Promise<void> {
  (await cookies()).delete(PORTAL_COOKIE);
  redirect("/");
}
