"use client";

/** A post that did not go out is said on the dashboard: Publish is a page nobody may open that day. */
import Link from "next/link";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { plural } from "@/lib/messages";

const WEEK_MS = 7 * 24 * 60 * 60 * 1000;

export function PostsFailed({ apiKey }: { apiKey: string }) {
  const [missed, setMissed] = useState(null as { failed: number; unsure: number } | null);
  useEffect(() => {
    let current = true;
    setMissed(null);
    // a key that may not read posts or a server that cannot be reached leaves the line out
    void Promise.resolve()
      .then(() => api.social())
      .then(({ posts }) => {
        if (!current) return;
        // one already posted again is answered for by the newer post
        const recent = posts.filter((p) => !p.posted_again && Date.now() - new Date(p.publish_at).getTime() < WEEK_MS);
        setMissed({ failed: recent.filter((p) => p.state === "failed").length, unsure: recent.filter((p) => p.state === "unknown").length });
      })
      .catch(() => {});
    return () => {
      current = false;
    };
  }, [apiKey]);
  if (!missed || missed.failed + missed.unsure === 0) return null;
  const said = [
    missed.failed ? `${plural(missed.failed, "post")} did not go out` : "",
    missed.unsure ? `${plural(missed.unsure, "post")} may not have gone out` : "",
  ].filter(Boolean);
  return (
    <p className="bad small">
      {said.join(" and ")} in the past week. <Link href="/publish">Open Publish</Link>
    </p>
  );
}
