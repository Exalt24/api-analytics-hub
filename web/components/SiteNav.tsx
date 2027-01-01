"use client";

import Link from "next/link";
import { AccessLink } from "@/components/AccessLink";

const PAGES = [
  ["/reports", "Reports"],
  ["/inventory", "Inventory"],
  ["/signing", "Signing"],
  ["/texting", "Texting"],
  ["/publish", "Publish"],
  ["/operations", "Operations"],
] as const;

/** The same links in the same order on every page, the one being read marked, so a person learns one set of places. */
export function SiteNav({ here }: { here: string }) {
  return (
    <nav className="pages" aria-label="Pages">
      {PAGES.map(([href, name]) => (
        <Link key={href} href={href} className="linkish" {...(href === here ? { "aria-current": "page" as const } : {})}>
          {name}
        </Link>
      ))}
      <AccessLink current={here === "/access"} />
      {here === "/" ? null : (
        <Link href="/" className="linkish">
          Back to the dashboard
        </Link>
      )}
    </nav>
  );
}
