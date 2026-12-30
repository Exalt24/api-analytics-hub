import type { Metadata } from "next";
import Link from "next/link";
import { TextingPanel } from "@/components/TextingPanel";

export const metadata: Metadata = { title: "Texting" };

export default function Page() {
  return (
    <main>
      <header className="top">
        <div>
          <h1>Texting</h1>
          <p className="sub">Send texts to people who agreed to them, and see what became of each one.</p>
        </div>
        <div className="controls">
          <Link href="/" className="linkish">
            Back to the dashboard
          </Link>
        </div>
      </header>
      <TextingPanel />
    </main>
  );
}
