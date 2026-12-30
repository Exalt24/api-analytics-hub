import type { Metadata } from "next";
import Link from "next/link";
import { PublishPanel } from "@/components/PublishPanel";

export const metadata: Metadata = { title: "Publish" };

export default function Page() {
  return (
    <main>
      <header className="top">
        <div>
          <h1>Publish</h1>
          <p className="sub">Post to Bluesky and Pinterest now or at a time you pick.</p>
        </div>
        <div className="controls">
          <Link href="/" className="linkish">
            Back to the dashboard
          </Link>
        </div>
      </header>
      <PublishPanel />
    </main>
  );
}
