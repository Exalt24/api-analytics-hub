"use client";

/** A product that has run out is said on the dashboard: the plan itself is on Inventory, which nobody may open that day. */
import Link from "next/link";
import { useEffect, useState } from "react";
import { loadPlanAction } from "@/app/inventory/actions";
import { plural } from "@/lib/messages";
import { dayWords } from "@/lib/history";

export function StockShort({ apiKey }: { apiKey: string }) {
  const [short, setShort] = useState(null as { out: number; more: number; asOf: string } | null);
  useEffect(() => {
    let current = true;
    setShort(null);
    // no plan, a key that may not read it or a server that cannot be reached leaves the line out
    void Promise.resolve()
      .then(() => loadPlanAction({ apiKey }))
      .then((result) => {
        if (!current || !result?.ok) return;
        const out = result.plan.lines.filter((l) => l.shortage === "out_of_stock").length;
        setShort({ out, more: result.plan.lines.filter((l) => l.shortage).length - out, asOf: result.plan.asOf });
      })
      .catch(() => {});
    return () => {
      current = false;
    };
  }, [apiKey]);
  if (!short || short.out + short.more === 0) return null;
  const said = short.out
    ? `${plural(short.out, "variant")} ${short.out === 1 ? "is" : "are"} out of stock${short.more ? ` and ${short.more} more ${short.more === 1 ? "is" : "are"} running short` : ""}`
    : `${plural(short.more, "variant")} ${short.more === 1 ? "is" : "are"} running short`;
  return (
    <p className="bad small">
      {said}, on the stock plan of {dayWords(short.asOf)}. <Link href="/inventory">Open Inventory</Link>
    </p>
  );
}
