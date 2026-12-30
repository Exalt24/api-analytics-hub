"use client";

import { useState } from "react";
import { api, errorText } from "@/lib/api";

/**
 * Sync Now.
 *
 * Three states, all visible: idle, in flight, and the outcome. A button that
 * looks identical while working is how a user clicks it four times and queues
 * four syncs, which the backend's claim lock will refuse anyway, so the only
 * thing the extra clicks produce is confusion.
 *
 * It reports ACCEPTED, never "done". The work is asynchronous, and telling
 * someone their data is refreshed before the sync has run is the fastest way to
 * make a correct dashboard look broken. So it offers a reload of the figures
 * for when the sync has had time to run.
 *
 * With "All connections" chosen it syncs every one of them, and names any it
 * could not start.
 */
export type SyncTarget = { id: string; name: string };

type Props = {
  targets: SyncTarget[];
  days: number;
  onAccepted: () => void;
};

const RELOAD = "Reload the figures in a minute to see the new numbers.";

export function SyncButton({ targets, days, onAccepted }: Props) {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [queued, setQueued] = useState(false);

  async function click() {
    if (busy || targets.length === 0) return;
    setBusy(true);
    setMessage("");
    setQueued(false);
    const results = await Promise.allSettled(targets.map((t) => api.syncNow(t.id, days)));
    const started: string[] = [];
    // the server's own reason: a viewer should read "role viewer may not write:sync", not "something went wrong"
    const refused: { name: string; reason: string }[] = [];
    results.forEach((result, i) => {
      if (result.status === "fulfilled") started.push(targets[i].name);
      else refused.push({ name: targets[i].name, reason: errorText(result.reason, "Could not reach the server. Try again.") });
    });
    const why = refused.map((r) => `${r.name}: ${r.reason}`).join(" ");
    if (refused.length === 0) setMessage(targets.length === 1 ? `Sync queued. ${RELOAD}` : `Sync queued for all ${targets.length} connections. ${RELOAD}`);
    else if (started.length === 0) setMessage(targets.length === 1 ? refused[0].reason : `Nothing was queued. ${why}`);
    else setMessage(`Sync queued for ${started.join(", ")}. Not queued. ${why}`);
    setBusy(false);
    if (started.length > 0) {
      setQueued(true);
      onAccepted();
    }
  }

  return (
    <div className="sync">
      {/* aria-disabled while it works, so a person on the keyboard keeps their place */}
      <button type="button" className="primary" onClick={click} disabled={targets.length === 0} aria-disabled={busy || undefined} aria-busy={busy}>
        {busy ? "Syncing..." : targets.length > 1 ? "Sync all now" : "Sync now"}
      </button>
      {/* always on the page, so a screen reader hears the words that arrive in it */}
      <span className="sync-msg" role="status">
        {message}
      </span>
      {queued ? (
        <button type="button" className="linkish" onClick={onAccepted}>
          Reload figures
        </button>
      ) : null}
    </div>
  );
}
