import type { Metadata } from "next";
import { ReportsPanel } from "@/components/ReportsPanel";
import { SiteNav } from "@/components/SiteNav";

export const metadata: Metadata = { title: "Reports" };

export default function Page() {
  return (
    <main>
      <header className="top">
        <div>
          <h1>Reports</h1>
          <p className="sub">Export a month of stored figures.</p>
        </div>
        <div className="controls">
          <SiteNav here="/reports" />
        </div>
      </header>
      <ReportsPanel />
    </main>
  );
}
