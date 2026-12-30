import type { Metadata } from "next";
import Link from "next/link";
import { AccessLink } from "@/components/AccessLink";
import { OperationsPanel } from "@/components/operations/OperationsPanel";

export const metadata: Metadata = { title: "Operations" };

export default function Page() {
  return (
    <main>
      <header className="top">
        <div>
          <h1>Operations</h1>
          <p className="sub">Shipments, disputes, receipts, ads and page comments.</p>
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
          <AccessLink />
          <Link href="/" className="linkish">
            Back to the dashboard
          </Link>
        </div>
      </header>
      <OperationsPanel />
    </main>
  );
}
