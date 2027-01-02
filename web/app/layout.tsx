import type { Metadata } from "next";
import { ConfirmWords } from "@/components/ConfirmWords";
import { FocusKeeper } from "@/components/FocusKeeper";
import { SkipLink } from "@/components/SkipLink";
import { ANNOUNCER_ID } from "@/lib/announce";
import "./globals.css";

export const metadata: Metadata = {
  title: "Analytics Hub",
  description: "Multi-tenant analytics over stored platform data",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <SkipLink />
        {children}
        {/* on every page from the start, so what is said in it later is heard (lib/announce.ts) */}
        <div id={ANNOUNCER_ID} className="announcer" aria-live="polite" aria-atomic="true" />
        <FocusKeeper />
        <ConfirmWords />
      </body>
    </html>
  );
}
