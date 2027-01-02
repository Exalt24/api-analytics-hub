"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { useReports } from "@/components/ReportsProvider";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { isViewer, type Account } from "@/lib/account";
import { createPresetStore, listPresets, syncStore, watchPulls, type PresetStore } from "@/lib/replicache/client";
import type { Preset } from "@/lib/replicache/preset";
import { focusOn, held, uncover } from "@/lib/focus";
import { useKept } from "@/lib/drafts";

const FORMAT_LABELS = { csv: "CSV", xlsx: "Excel", pdf: "PDF" } as const;
/** Past this many, a box to find one by name appears. */
const FIND_PAST = 12;

const settingsText = (p: Pick<Preset, "format" | "includeSummary">): string => `${FORMAT_LABELS[p.format]} ${p.includeSummary ? "with" : "without"} the AI summary`;

/**
 * Saved export settings that work with no network. The presets live in this browser's IndexedDB through
 * Replicache, a save or delete takes effect on the page at once, and the queued changes go to
 * /api/replicache/push when the network is back. The same key on another device receives them by pull.
 * It reads the key and the current format and summary switch from the Reports context.
 */
export function PresetsPanel({ account }: { account?: Account }) {
  const { state, setFormat, setIncludeSummary } = useReports();
  const key = state.tenantKey;
  const [store, setStore] = useState(null as PresetStore | null);
  const [presets, setPresets] = useState([] as Preset[]);
  const [pending, setPending] = useState(0);
  const [online, setOnline] = useState(true);
  // whether the server has answered here at all, and whether it failed to the last time: until it has, an empty list says nothing of other devices
  const [heard, setHeard] = useState(false);
  const [failing, setFailing] = useState(false);
  const [name, setName] = useKept("preset-name", "");
  const [find, setFind] = useState("");
  const [problem, setProblem] = useState("");
  // counts the refusals, so that the same sentence said again is a new line and is read out again
  const [refusals, setRefusals] = useState(0);
  const [done, setDone] = useState("");
  // The preset just deleted, kept so one press brings it back.
  const [removed, setRemoved] = useState(undefined as Preset | undefined);
  const [supported, setSupported] = useState(true);
  // Delete and Undo remove the button that was pressed, so the focus is handed to the words that took its place.
  const toRemoved = useRef(false);
  const toRestored = useRef("");
  const answers = useRef<HTMLDivElement>(null);
  // the sentence pins to the foot of the window, which is where a button reached by Tab can be
  useEffect(() => uncover(answers.current), [done, removed]);

  // One Replicache instance per key; it is closed when the key changes or the page goes away.
  useEffect(() => {
    setRemoved(undefined);
    setDone("");
    setHeard(false);
    setFailing(false);
    if (!key) {
      setStore(null);
      setPresets([]);
      return;
    }
    // No IndexedDB (a locked down browser, or a test DOM): there is nowhere to keep presets, so none are offered.
    if (typeof indexedDB === "undefined") {
      setSupported(false);
      return;
    }
    const rep = createPresetStore({ apiKey: key, pullInterval: 10_000 });
    setStore(rep);
    setOnline(rep.online);
    rep.onOnlineChange = setOnline;
    watchPulls(rep, (ok) => {
      setFailing(!ok);
      if (ok) setHeard(true);
    });
    const refreshPending = () => void rep.experimentalPendingMutations().then((m) => setPending(m.length));
    rep.onSync = (syncing) => {
      if (!syncing) refreshPending();
    };
    const stop = rep.subscribe(listPresets, {
      onData: (list) => {
        setPresets(list);
        refreshPending();
      },
    });
    const pullNow = () => void syncStore(rep, { send: false });
    // back online: what waited is sent at once, not when the retry timer next comes round
    const reconnected = () => void syncStore(rep, { now: true });
    window.addEventListener("online", reconnected);
    pullNow();
    return () => {
      window.removeEventListener("online", reconnected);
      stop();
      void rep.close();
    };
  }, [key]);

  // After a change: send it, then pull so the server's answer settles the pending count.
  const syncSoon = useCallback((rep: PresetStore) => void syncStore(rep), []);

  async function onSave(e: FormEvent): Promise<void> {
    e.preventDefault();
    if (!store) return;
    const trimmed = name.trim();
    setDone("");
    setRemoved(undefined);
    const nameBox = (e.currentTarget as HTMLFormElement).querySelector<HTMLInputElement>("#preset-name");
    // the keyboard goes to the box that needs filling, as on the other forms
    const refuse = (why: string) => {
      setRefusals((n) => n + 1);
      setProblem(why);
      focusOn(nameBox);
    };
    if (!trimmed) return refuse("Give the preset a name.");
    if (presets.some((p) => p.name.toLowerCase() === trimmed.toLowerCase())) return refuse(`${trimmed} already exists. Pick another name.`);
    setProblem("");
    await store.mutate.savePreset({ id: crypto.randomUUID(), name: trimmed.slice(0, 60), format: state.format, includeSummary: state.includeSummary });
    setName("");
    setDone(`Saved ${trimmed}.`);
    syncSoon(store);
  }

  async function onDelete(preset: Preset): Promise<void> {
    if (!store) return;
    setDone("");
    // a refusal about this name is over once the preset that held the name is gone
    setProblem("");
    toRemoved.current = true;
    await store.mutate.deletePreset({ id: preset.id });
    setRemoved(preset);
    syncSoon(store);
  }

  async function onUndo(): Promise<void> {
    if (!store || !removed) return;
    toRestored.current = removed.id;
    await store.mutate.savePreset(removed);
    setDone(`Restored ${removed.name}.`);
    setRemoved(undefined);
    syncSoon(store);
  }

  function onUse(preset: Preset): void {
    setFormat(preset.format);
    setIncludeSummary(preset.includeSummary);
    setRemoved(undefined);
    setDone(`Using ${preset.name}: ${settingsText(preset)}.`);
  }

  // nothing is synced with a key the server turned away, whatever the queue says
  const status = account?.state === "refused"
    ? "Presets cannot sync until the key is accepted."
    : !online
    ? "Offline. Changes stay on this device."
    : pending > 0
      ? `${pending} ${pending === 1 ? "change" : "changes"} waiting to sync.`
      : failing
        ? "The server could not sync the presets. It is tried again."
        : heard
          ? "Everything is synced."
          : "Looking for saved presets.";
  const reads = account !== undefined && isViewer(account);
  const shown = find.trim() ? presets.filter((p) => p.name.toLowerCase().includes(find.trim().toLowerCase())) : presets;

  return (
    // the export card is drawn straight above, and nothing else puts room between the two
    <Card className="mt-4">
      <CardHeader>
        <CardTitle>Saved presets</CardTitle>
        <CardDescription>Keep a format and summary choice under a name. They work offline and sync when you are back.</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {/* on the page before there is a key, so its words arrive in a region a screen reader already knows */}
        <p className="text-sm empty:absolute" role="status" aria-live="polite" data-testid="sync-status">
          {key ? status : ""}
        </p>
        {!key ? (
          <p className="text-muted-foreground text-sm">Add your key above to see your presets.</p>
        ) : (
          <>
            {reads ? (
              <p className="text-muted-foreground text-sm">A viewer key can use presets. Saving and deleting need an operator or admin key.</p>
            ) : (
            <form data-kept="state" onSubmit={(e) => void held(() => onSave(e))} className="flex flex-col gap-2" noValidate>
              <Label htmlFor="preset-name">Preset name</Label>
              <div className="flex gap-2">
                <Input id="preset-name" value={name} maxLength={60} aria-invalid={problem ? true : undefined} aria-describedby={problem ? "preset-refused preset-limit" : "preset-limit"} onChange={(e) => setName(e.target.value)} />
                <Button type="submit" disabled={!store}>
                  Save preset
                </Button>
              </div>
              <p className="text-muted-foreground text-sm" id="preset-limit">
                Up to 60 characters.
              </p>
              {supported ? undefined : <p className="text-muted-foreground text-sm">This browser cannot keep presets.</p>}
              {problem ? (
                <p key={refusals} id="preset-refused" className="text-destructive text-sm" role="alert">
                  {problem}
                </p>
              ) : undefined}
              <p className="text-muted-foreground text-sm">Saves {settingsText(state)}.</p>
            </form>
            )}
            {presets.length > FIND_PAST ? (
              <div className="flex flex-col gap-2">
                <Label htmlFor="preset-find">Find a preset</Label>
                <Input id="preset-find" type="search" value={find} onChange={(e) => setFind(e.target.value)} />
              </div>
            ) : null}
            <ul className="flex flex-col gap-2" aria-label="Saved presets">
              {/* COPY-OK: two short sentences, what is missing and what to do */}
              {presets.length === 0 && heard ? <li className="text-muted-foreground list-none text-sm">No presets yet.{reads ? "" : " Name this choice and save it."}</li> : undefined}
              {presets.length === 0 && !heard && (failing || !online) ? <li className="text-muted-foreground list-none text-sm">No presets are kept on this device. Any saved on others appear once it can sync.</li> : undefined}
              {presets.length > 0 && shown.length === 0 ? <li className="text-muted-foreground list-none text-sm">No preset has that name.</li> : undefined}
              {shown.map((p) => (
                <li
                  key={p.id}
                  className="flex flex-wrap items-center justify-between gap-2"
                  ref={(el) => {
                    if (el && toRestored.current === p.id) {
                      toRestored.current = "";
                      focusOn(el);
                    }
                  }}
                >
                  <span>
                    {p.name}{" "}
                    <span className="text-muted-foreground text-sm">
                      ({FORMAT_LABELS[p.format]}
                      {p.includeSummary ? ", summary" : ""})
                    </span>
                  </span>
                  <span className="flex flex-wrap gap-2">
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={() => onUse(p)}
                      // the name is beside the buttons already, and a long one inside them pushed Delete off a phone
                      aria-label={`Use ${p.name}`}
                    >
                      Use
                    </Button>
                    {reads ? null : (
                      <Button type="button" variant="outline" size="sm" aria-label={`Delete ${p.name}`} onClick={() => void onDelete(p)}>
                        Delete
                      </Button>
                    )}
                  </span>
                </li>
              ))}
            </ul>
            <div aria-live="polite" className={done ? "said text-sm" : "text-sm"} ref={answers}>
              {removed ? (
                <p
                  ref={(el) => {
                    if (el && toRemoved.current) {
                      toRemoved.current = false;
                      focusOn(el);
                    }
                  }}
                >
                  Deleted {removed.name}.{" "}
                  <button
                    type="button"
                    className="linkish"
                    onClick={() => void onUndo()}
                  >
                    Undo
                  </button>
                </p>
              ) : null}
              {done ? <p>{done}</p> : null}
            </div>
          </>
        )}
      </CardContent>
    </Card>
  );
}
