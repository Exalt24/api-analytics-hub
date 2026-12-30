"use client";

import Link from "next/link";
import { useRole } from "@/lib/account";

/** The link to Access, which only an admin key can use: it is not offered to a key known to be a viewer's or an operator's. */
export function AccessLink() {
  const role = useRole();
  if (role !== null && role !== "admin") return null;
  return (
    <Link href="/access" className="linkish">
      Access
    </Link>
  );
}
