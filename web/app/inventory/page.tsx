import type { Metadata } from "next";
import { InventoryPanel } from "@/components/InventoryPanel";
import { SiteNav } from "@/components/SiteNav";

export const metadata: Metadata = { title: "Inventory" };

export default function Page() {
  return (
    <main>
      <header className="top">
        <div>
          <h1>Inventory</h1>
          <p className="sub">Reorder planning from stored stock and sales. Nothing here calls the shop.</p>
        </div>
        <div className="controls">
          <SiteNav here="/inventory" />
        </div>
      </header>
      <InventoryPanel />
    </main>
  );
}
