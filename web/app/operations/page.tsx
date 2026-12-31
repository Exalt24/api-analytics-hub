import type { Metadata } from "next";
import { OperationsPanel } from "@/components/operations/OperationsPanel";
import { SiteNav } from "@/components/SiteNav";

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
          <SiteNav here="/operations" />
        </div>
      </header>
      <OperationsPanel />
    </main>
  );
}
