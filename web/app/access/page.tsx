import type { Metadata } from "next";
import { AccessPanel } from "@/components/AccessPanel";
import { SiteNav } from "@/components/SiteNav";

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
          <SiteNav here="/access" />
        </div>
      </header>
      <AccessPanel />
    </main>
  );
}
