import type { Metadata } from "next";
import { headers } from "next/headers";
import Link from "next/link";
import { tenantSlugFromHost } from "@/lib/portal";

export const metadata: Metadata = { title: "Page not found" };

/** A wrong address, with a way back. On a client portal's own host the only way offered is that portal. */
export default async function NotFound() {
  const portal = tenantSlugFromHost((await headers()).get("host"), process.env.PORTAL_BASE_DOMAIN) !== null;
  return (
    <main>
      <h1>Page not found</h1>
      <p className="sub">There is nothing at this address.</p>
      <p className="controls">
        {portal ? (
          <a href="/">Go to the portal</a>
        ) : (
          <>
            <Link href="/">Dashboard</Link>
            <Link href="/inventory">Inventory</Link>
            <Link href="/reports">Reports</Link>
          </>
        )}
      </p>
    </main>
  );
}
