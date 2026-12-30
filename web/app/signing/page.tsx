import type { Metadata } from "next";
import Link from "next/link";
import { AccessLink } from "@/components/AccessLink";
import { SigningPanel } from "@/components/SigningPanel";

export const metadata: Metadata = { title: "Signing" };

export default function Page() {
  return (
    <main>
      <header className="top">
        <div>
          <h1>Signing</h1>
          <p className="sub">Send a client a document to sign and keep the certificate.</p>
        </div>
        <div className="controls">
          <Link href="/reports" className="linkish">
            Reports
          </Link>
          <Link href="/inventory" className="linkish">
            Inventory
          </Link>
          <Link href="/operations" className="linkish">
            Operations
          </Link>
          <AccessLink />
          <Link href="/" className="linkish">
            Back to the dashboard
          </Link>
        </div>
      </header>
      <SigningPanel />
    </main>
  );
}
