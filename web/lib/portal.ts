/**
 * Subdomain client portals: `alpha.portal.example.com` is Alpha's portal, and only Alpha's.
 *
 * THE HOST DECIDES WHICH PORTAL, THE KEY DECIDES WHO MAY ENTER. The host header picks a
 * tenant slug (`tenantSlugFromHost`), and a viewer key is accepted there only when the key
 * belongs to that same tenant (`authorizePortal`). A key for tenant B typed into tenant A's
 * portal is refused with 403, so a client who learns another client's subdomain gets a
 * sign-in page and nothing else. Data is then read through `withTenant`, so the row level
 * security from migrations/001 does the filtering and this file never writes a tenant
 * WHERE clause.
 */
import { sql } from "kysely";
import { AuthError, resolvePrincipal, type Principal } from "@/lib/server/auth";
import { withTenant, type Db } from "@/lib/server/db";
import { MAX_QUERY_LENGTH, closeQueries } from "@/lib/server/search";
import { readMonthlySnapshot, type ReportData } from "@/lib/report/data";

/** The sign-in cookie. Host only, so one portal's key is never sent to another subdomain. */
export const PORTAL_COOKIE = "portal_key";

/** The longest key the sign-in form sends and the server reads, the same bound the exports hold a key to. */
export const PORTAL_KEY_MAX = 200;

/** Subdomains that are the product's own, never a client's portal. */
export const RESERVED_LABELS: ReadonlySet<string> = new Set([
  "www",
  "api",
  "admin",
  "app",
  "portal",
  "mail",
  "static",
  "assets",
]);

/** One DNS label: letters, digits and inner hyphens, 63 characters at most. */
const LABEL = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/;

/** Lower case, one trailing dot and the port removed. Whatever else is in it is refused later by the one label rule. */
function normaliseHost(raw: string): string {
  let h = raw.trim().toLowerCase();
  h = h.replace(/:\d{1,5}$/, "");
  if (h.endsWith(".")) h = h.slice(0, -1);
  return h;
}

/**
 * The tenant slug a Host header names, or null. Exactly one label in front of the base
 * domain: `alpha.portal.example.com` is `alpha`, while `portal.example.com`,
 * `a.b.portal.example.com`, `alpha.portal.example.com.evil.test` and `evilportal.example.com`
 * are all null. An empty or missing base domain turns portals off.
 */
export function tenantSlugFromHost(host: string | null | undefined, baseDomain: string | undefined): string | null {
  if (!host || !baseDomain) return null;
  const base = normaliseHost(baseDomain);
  const h = normaliseHost(host);
  if (!base || !h) return null;
  const suffix = `.${base}`;
  if (!h.endsWith(suffix)) return null;
  const label = h.slice(0, -suffix.length);
  if (!LABEL.test(label) || RESERVED_LABELS.has(label)) return null;
  return label;
}

export type PortalTenant = { id: string; name: string };

export type PortalAccess =
  | { ok: true; tenant: PortalTenant; principal: Principal }
  | { ok: false; status: 401 | 403 | 503; message: string };

/**
 * Open the portal for `slug` with a key. The key is resolved first (api_key is the one table
 * read before a tenant is known), then the tenant's own row is read with that tenant set, where
 * the `tenant` table's forced row level security shows it only its own row. The slug on that row
 * must equal the host's slug. So a bad key is 401, and a valid key at another tenant's portal, or
 * at a subdomain no tenant owns, is the same 403: the portal never says which subdomains exist.
 * A database that fails says nothing about the key, so that is 503 and never a refusal.
 */
export async function authorizePortal(db: Db, slug: string, rawKey: string): Promise<PortalAccess> {
  try {
    const principal: Principal = await resolvePrincipal(db, rawKey);
    const tenant = await withTenant(db, principal.tenantId, (trx) =>
      trx.selectFrom("tenant").select(["id", "name", "slug"]).executeTakeFirst(),
    );
    if (!tenant || tenant.slug !== slug) {
      return { ok: false, status: 403, message: "this key does not open this portal" };
    }
    return { ok: true, tenant: { id: tenant.id, name: tenant.name }, principal };
  } catch (err) {
    if (!(err instanceof AuthError)) return { ok: false, status: 503, message: "the key could not be checked" };
    return { ok: false, status: err.status === 403 ? 403 : 401, message: err.message };
  }
}

/** The Set-Cookie header of the sign-in cookie; null signs out. */
export function portalCookie(key: string | null): string {
  const secure = process.env.NODE_ENV === "production" ? "; Secure" : "";
  return `${PORTAL_COOKIE}=${key === null ? "" : encodeURIComponent(key)}; Path=/; HttpOnly; SameSite=Lax${key === null ? "; Max-Age=0" : ""}${secure}`;
}

/**
 * The answer to a download that could not be given: a page with the reason and the two ways on, where an empty error would leave a
 * blank tab. `message` and `again` are the caller's own fixed text and checked values, never anything typed by a visitor.
 */
export function refusalPage(status: number, message: string, again: string): Response {
  // COPY-OK: the page's markup; the words in it are its short heading, sentence and links
  const html = `<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Client portal</title></head><body><main><h1>Client portal</h1><p>${message}</p>${status === 401 || again === "/" ? `<p><a href="${again}">${status === 401 ? "Sign in" : "Back to the portal"}</a></p>` : `<p><a href="${again}">Try again</a></p><p><a href="/">Back to the portal</a></p>`}</main></body></html>`;
  return new Response(html, { status, headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store" } });
}

/** For a download asked for after the session ended: sign in, and be brought back to the document's page. */
export function signInFirst(id: string): Response {
  return refusalPage(401, "Sign in with your viewer key first.", `/?next=${encodeURIComponent(`/sign/${id}`)}`);
}

/** The months that have figures, newest first, and the latest day among them. */
export type PortalSummary = { months: string[]; latestDay: string | null };

/** What the portal home offers: read with the tenant set, so only this tenant's rows are looked at. */
export async function readPortalSummary(db: Db, tenantId: string): Promise<PortalSummary> {
  return withTenant(db, tenantId, async (trx) => {
    const month = sql<string>`to_char(s.observed_on, 'YYYY-MM')`;
    const rows = await trx
      .selectFrom("metric_snapshot as s")
      .innerJoin("metric as m", "m.key", "s.metric_key")
      .select([month.as("month"), sql<string>`max(s.observed_on)::text`.as("latest")])
      .where("m.kind", "=", "delta")
      .where("m.unit", "in", ["count", "minor_currency"])
      .groupBy(month)
      .orderBy(month, "desc")
      .execute();
    return { months: rows.map((r) => r.month), latestDay: rows[0]?.latest ?? null };
  });
}

/** One month as the report has it, so the portal and the downloaded files show the same figures. */
export function readPortalMonth(db: Db, tenantId: string, month: string, today: string, reportsFrom?: string | null): Promise<ReportData> {
  return withTenant(db, tenantId, (trx) => readMonthlySnapshot(trx, month, today, reportsFrom));
}

export type PortalQuery = { query: string; clicks: number; impressions: number };

/**
 * What people searched to find the tenant in the last 28 days, and, when asked, the stored queries like `like`. A key held to a later month
 * (`reportsFrom`, YYYY-MM) is given nothing from before it.
 */
export async function readPortalSearch(db: Db, tenantId: string, like = "", reportsFrom?: string | null): Promise<{ top: PortalQuery[]; like: string[] }> {
  const floor = reportsFrom ? `${reportsFrom}-01` : null;
  return withTenant(db, tenantId, async (trx) => {
    const { rows } = await sql<{ query: string; clicks: string; impressions: string }>`
      select lower(key) as query, sum(clicks) as clicks, sum(impressions) as impressions from search_top_row
      where dimension = 'query' and observed_on >= greatest(current_date - 28, ${floor}::date)
      group by lower(key) order by sum(clicks) desc, sum(impressions) desc, lower(key) limit 10`.execute(trx);
    const top = rows.map((r) => ({ query: r.query, clicks: Number(r.clicks), impressions: Number(r.impressions) }));
    const asked = like.trim().slice(0, MAX_QUERY_LENGTH);
    // nothing to compare against, and the vector extension is not asked for, until a property has been synced
    const near = asked && top.length > 0 ? await closeQueries(trx, asked, 10) : [];
    return { top, like: near };
  });
}
