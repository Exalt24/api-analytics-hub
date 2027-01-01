"use client";

/** A product that has run out is said on the dashboard: the plan itself is on Inventory, which nobody may open that day. */
import Link from "next/link";
import { useEffect, useState } from "react";
import { loadPlanAction } from "@/app/inventory/actions";
import { plural } from "@/lib/messages";
import { dayWords } from "@/lib/history";

export function StockShort({ apiKey }: { apiKey: string }) {
  const [short, setShort] = useState(null as { out: number; more: number; undone: boolean; asOf: string } | null);
  useEffect(() => {
    let current = true;
    setShort(null);
    // no plan, a key that may not read it or a server that cannot be reached leaves the line out
    void Promise.resolve()
      .then(() => loadPlanAction({ apiKey }))
      .then((result) => {
        if (!current || !result?.ok) return;
        const out = result.plan.lines.filter((l) => l.shortage === "out_of_stock").length;
        // goods cancelled or taken back that the plan still counts, when it could not be worked out again
        const undone = result.plan.lines.some((l) => (l.takenBackSince ?? 0) > 0 || (l.inboundCancelled ?? 0) > l.orderedSince);
        setShort({ out, more: result.plan.lines.filter((l) => l.shortage).length - out, undone, asOf: result.plan.asOf });
      })
      .catch(() => {});
    return () => {
      current = false;
    };
  }, [apiKey]);
  if (!short) return null;
  if (short.undone)
    return (
      <p className="bad small">
        The stock plan of {dayWords(short.asOf)} still counts goods that were cancelled or taken back, so more may be short than it says. <Link href="/inventory">Open Inventory</Link>
      </p>
    );
  if (short.out + short.more === 0) return null;
  const said = short.out
    ? `${plural(short.out, "variant")} ${short.out === 1 ? "is" : "are"} out of stock${short.more ? ` and ${short.more} more ${short.more === 1 ? "is" : "are"} running short` : ""}`
    : `${plural(short.more, "variant")} ${short.more === 1 ? "is" : "are"} running short`;
  return (
    <p className="bad small">
      {said}, on the stock plan of {dayWords(short.asOf)}. <Link href="/inventory">Open Inventory</Link>
    </p>
  );
}
