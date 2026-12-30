import type { Metadata } from "next";
import Link from "next/link";
import { AccessPanel } from "@/components/AccessPanel";

export const metadata: Metadata = { title: "Clients and access" };

export default function Page() {
  return (
    <main>
      <header className="top">
        <div>
          <h1>Clients and access</h1>
          <p className="sub">Make and revoke keys, connect a store and add a client.</p>
        </div>
        <div className="controls">
          <Link href="/reports" className="linkish">
            Reports
          </Link>
          <Link href="/inventory" className="linkish">
            Inventory
          </Link>
          <Link href="/signing" className="linkish">
            Signing
          </Link>
          <Link href="/operations" className="linkish">
            Operations
          </Link>
          <Link href="/" className="linkish">
            Back to the dashboard
          </Link>
        </div>
      </header>
      <AccessPanel />
    </main>
  );
}
