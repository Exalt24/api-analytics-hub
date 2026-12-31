"use client";

/** A monthly report that could not go out, or went out short, is said on the dashboard too: the reason is on Reports, which nobody may open that month. */
import Link from "next/link";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";

export function MailProblem({ apiKey }: { apiKey: string }) {
  const [wrong, setWrong] = useState(false);
  useEffect(() => {
    let current = true;
    setWrong(false);
    // a key that may not read it, or a server that cannot be reached, leaves the line out
    void Promise.resolve()
      .then(() => api.mailSchedule())
      .then((state) => current && setWrong(!!state.problem))
      .catch(() => {});
    return () => {
      current = false;
    };
  }, [apiKey]);
  if (!wrong) return null;
  return (
    <p className="bad small">
      The monthly report email has a problem. <Link href="/reports">Open Reports to see it</Link>
    </p>
  );
}
