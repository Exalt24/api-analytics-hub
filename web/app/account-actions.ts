"use server";

/** For the Inventory and Reports pages, which read the database through this server: whether a key is accepted and which role it has. */
import { z } from "zod";
import type { Account } from "@/lib/account";
import { AuthError, resolvePrincipal } from "@/lib/server/auth";
import { getDb, withTenant } from "@/lib/server/db";

const REQUEST = z.object({ apiKey: z.string().min(8).max(200) });

export async function accountAction(raw: unknown): Promise<Account> {
  const parsed = REQUEST.safeParse(raw);
  if (!parsed.success) return { state: "refused" };
  try {
    const db = await getDb();
    const principal = await resolvePrincipal(db, parsed.data.apiKey);
    const tenant = await withTenant(db, principal.tenantId, (trx) => trx.selectFrom("tenant").select(["name", "slug"]).executeTakeFirst());
    return { state: "ok", role: principal.role, name: tenant?.name, slug: tenant?.slug };
  } catch (err) {
    return err instanceof AuthError ? { state: "refused" } : { state: "unchecked" };
  }
}
