"use client";

/** A dispute with a date to meet is said on the dashboard: the queue itself is on Operations, which nobody may open that day. */
import Link from "next/link";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { plural, shortDay } from "@/lib/messages";

const PRESSING = new Set(["OVERDUE", "DUE_SOON"]);

export function DisputesDue({ apiKey }: { apiKey: string }) {
  const [due, setDue] = useState([] as { bucket: string; evidence_due_by: string | null }[]);
  useEffect(() => {
    let current = true;
    setDue([]);
    // a key that may not read them, or a server that cannot be reached, leaves the line out: the dashboard says its own failures
    void Promise.resolve()
      .then(() => api.disputes())
      // a disconnected store's are counted too: disconnecting it does not move the bank's date
      .then((desk) => current && setDue([...desk.queue, ...(desk.left ?? [])].filter((d) => PRESSING.has(d.bucket))))
      .catch(() => {});
    return () => {
      current = false;
    };
  }, [apiKey]);
  if (due.length === 0) return null;
  const first = due.map((d) => d.evidence_due_by).filter((at): at is string => !!at).sort()[0];
  const by = first ? shortDay(first) : "";
  // a date already past is called that
  const late = due.some((d) => d.bucket === "OVERDUE");
  return (
    <p className="bad small">
      {plural(due.length, "payment dispute")} {due.length === 1 ? "needs" : "need"} evidence now{by ? (late ? `, the earliest was due ${by}` : `, the first by ${by}`) : ""}. <Link href="/operations#disputes-heading">Open Operations</Link>
    </p>
  );
}