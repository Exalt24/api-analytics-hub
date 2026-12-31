import type { Metadata } from "next";
import { PublishPanel } from "@/components/PublishPanel";
import { SiteNav } from "@/components/SiteNav";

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
          <SiteNav here="/publish" />
        </div>
      </header>
      <PublishPanel />
    </main>
  );
}
