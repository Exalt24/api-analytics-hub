"use client";

import { useEffect, useRef, useState } from "react";
import { useOnePress } from "@/components/OnePress";
import { api, ApiError, errorText, unanswered, type SyncRun } from "@/lib/api";
import { runProblem } from "@/lib/sync-words";

/**
 * Sync Now.
 *
 * The server answers at once and syncs afterwards, so "accepted" is never reported as done. The button stays busy while the sync log is read every
 * couple of seconds, and when the run has ended the page loads its figures again and says how it went. A run that outlasts the wait is said to be
 * still going, with a button to load the figures later.
 *
 * With "All connections" chosen it syncs every one of them, and names any it could not start.
 */
export type SyncTarget = { id: string; name: string };

type Props = {
  targets: SyncTarget[];
  days: number;
  /** The connection chosen on the page: what was said about another one is taken down. */
  scope?: string;
  onFinished: () => void;
  /** The sync log as the page last read it. */
  running?: readonly SyncRun[];
};

export const POLL_MS = 2000;
/** About three minutes of looking. */
export const POLL_LIMIT = 90;
/** Looks in a row at which nothing could be read before the server is said to have stopped answering. */
export const UNHEARD_LIMIT = 5;

/** A run being waited for. `since` is when it was asked for, null for one that was already going. */
type Watched = SyncTarget & { since: number | null; runId?: string };
type Ended = { name: string; run: SyncRun };

/** The run that answers for this press: the one started since, or else the one going now. */
function runOf(watched: Watched, runs: readonly SyncRun[]): SyncRun | undefined {
  if (watched.runId) return runs.find((r) => r.id === watched.runId);
  const since = watched.since;
  const newer = since === null ? undefined : runs.find((r) => r.started_at !== null && Date.parse(r.started_at) >= since);
  return newer ?? runs.find((r) => r.status === "running") ?? (since === null ? runs[0] : undefined);
}

function outcome(ended: readonly Ended[]): string {
  const failed = ended.filter((e) => e.run.status === "failed");
  const partial = ended.filter((e) => e.run.status === "partial");
  const said = failed.map((e) => `The sync of ${e.name} failed. ${runProblem(e.run)}`);
  if (failed.length === 0) said.push("Updated just now.");
  else if (failed.length < ended.length) said.push("The rest is updated.");
  for (const e of partial) if (e.run.error_detail) said.push(`${e.name}: ${e.run.error_detail}`);
  const unshared = partial.filter((e) => !e.run.error_detail);
  if (unshared.length > 0) said.push(`Buyer counts are missing for ${unshared.map((e) => e.name).join(", ")}, since the store does not share them with this app.`);
  return said.join(" ");
}

export function SyncButton({ targets, days, scope = "", onFinished, running }: Props) {
  const [busy, setBusy] = useState(false);
  const one = useOnePress(busy);
  const [message, setMessage] = useState("");
  const [late, setLate] = useState(false);
  // the newest one: the period on the page may be changed while the sync runs
  const finished = useRef(onFinished);
  finished.current = onFinished;
  const shown = useRef(true);
  const working = useRef(false);
  /** Runs this button has waited for, so that one still going after the wait is not picked up again. */
  const followed = useRef(new Set<string>());

  useEffect(() => {
    shown.current = true;
    return () => {
      shown.current = false;
    };
  }, []);

  useEffect(() => {
    if (working.current) return;
    setMessage("");
    setLate(false);
  }, [scope]);

  /** Read the log until every run has ended, the wait runs out, or the server stops answering. */
  async function watch(waiting: Watched[], ended: Ended[]): Promise<"ended" | "late" | "unheard"> {
    let left = waiting;
    let unheard = 0;
    for (let look = 0; look < POLL_LIMIT && left.length > 0; look += 1) {
      await new Promise((resolve) => setTimeout(resolve, POLL_MS));
      if (!shown.current) return "late";
      const still: Watched[] = [];
      let heard = false;
      for (const one of left) {
        // a log that cannot be read this time is read again at the next look
        const read = await api.runs(one.id).catch(() => null);
        if (read) heard = true;
        const run = read ? runOf(one, read.runs) : undefined;
        if (run) followed.current.add(run.id);
        if (run && run.status !== "running") ended.push({ name: one.name, run });
        else still.push({ ...one, runId: run?.id ?? one.runId });
      }
      left = still;
      unheard = heard ? 0 : unheard + 1;
      if (unheard >= UNHEARD_LIMIT) return "unheard";
    }
    return left.length === 0 ? "ended" : "late";
  }

  // a run already going when the log was read, after a reload for one, is waited for like a press
  const open = (running ?? []).filter((r) => r.status === "running");
  const openIds = open.map((r) => r.id).join(",");
  useEffect(() => {
    if (working.current) return;
    const going = targets.flatMap((target): Watched[] => {
      const run = open.find((r) => r.connection_id === target.id && !followed.current.has(r.id));
      return run ? [{ ...target, since: null, runId: run.id }] : [];
    });
    if (going.length === 0) return;
    working.current = true;
    setBusy(true);
    setLate(false);
    setMessage("Syncing. The figures update here when it is done.");
    void settled(going, [], "");
  }, [openIds]);

  /** Wait for the runs, then say how they went and let the button be pressed again. */
  async function settled(waiting: Watched[], short: string[], notStarted: string) {
    const ended: Ended[] = [];
    const came = await watch(waiting, ended);
    if (!shown.current) return;
    // figures that are on the screen are kept when the server cannot be asked for new ones
    if (came !== "unheard") finished.current();
    setLate(came !== "ended");
    setMessage(
      came === "ended"
        ? `${[outcome(ended), ...short].join(" ")}${notStarted}`
        : came === "late"
          ? `Still syncing. Press Reload figures in a few minutes.${notStarted}`
          : `The server stopped answering, so how the sync went is not known. Press Reload figures when it is back.${notStarted}`,
    );
    working.current = false;
    setBusy(false);
  }

  async function click() {
    // another period or store picked while a sync runs is a different press: it is said, not dropped
    if (targets.length === 0 || one.turnedAway(`${days} ${targets.map((t) => t.id).join(",")}`)) return;
    if (working.current) return;
    working.current = true;
    setBusy(true);
    setMessage("");
    setLate(false);
    const results = await Promise.allSettled(targets.map((t) => api.syncNow(t.id, days)));
    const waiting: Watched[] = [];
    // the server's own reason: a viewer should read "role viewer may not write:sync", not "something went wrong"
    const refused: { name: string; reason: string }[] = [];
    // asked, with no answer back: the server may be syncing it, so it is not said as not started
    const lost: string[] = [];
    // the platforms that serve less far back than was asked for
    const short: string[] = [];
    results.forEach((result, i) => {
      if (result.status === "fulfilled") {
        waiting.push({ ...targets[i], since: Date.parse(result.value.queued_at) });
        if (result.value.limited_to_days) short.push(`${targets[i].name} only gives the last ${result.value.limited_to_days} days, so earlier days were left as they were.`);
      }
      // one already going is waited for like our own
      else if (result.reason instanceof ApiError && result.reason.status === 409 && result.reason.message.includes("already running")) waiting.push({ ...targets[i], since: null });
      else if (unanswered(result.reason)) lost.push(targets[i].name);
      else refused.push({ name: targets[i].name, reason: errorText(result.reason, "Could not reach the server. Try again.") });
    });
    const why = refused.map((r) => `${r.name}: ${r.reason}`).join(" ");
    const names = lost.length > 1 ? `${lost.slice(0, -1).join(", ")} and ${lost[lost.length - 1]}` : lost[0];
    const unheardOf = lost.length === 0 ? "" : `No answer came back for ${names}, so the sync may be running. Look at the sync log before pressing again.`;
    const notStarted = [refused.length === 0 ? "" : `Not started. ${why}`, unheardOf].map((words) => (words ? ` ${words}` : "")).join("");
    if (waiting.length === 0 && lost.length > 0) {
      // the log and the figures are read again, since a run may be there
      finished.current();
      setMessage(notStarted.trim());
    } else if (waiting.length === 0) {
      setMessage(targets.length === 1 ? refused[0].reason : `Nothing was started. ${why}`);
    } else {
      setMessage(`Syncing. The figures update here when it is done.${notStarted}`);
      await settled(waiting, short, notStarted);
      return;
    }
    working.current = false;
    setBusy(false);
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
      {one.note}
      {late ? (
        <button type="button" className="linkish" onClick={() => finished.current()}>
          Reload figures
        </button>
      ) : null}
    </div>
  );
}
