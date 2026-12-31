import type { Metadata } from "next";
import { SigningPanel } from "@/components/SigningPanel";
import { SiteNav } from "@/components/SiteNav";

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
          <SiteNav here="/signing" />
        </div>
      </header>
      <SigningPanel />
    </main>
  );
}
