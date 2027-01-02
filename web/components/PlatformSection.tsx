"use client";

import { useEffect, useId, useState, type FormEvent, type ReactNode } from "react";
import { Answer, answerId, withGap } from "@/components/Answer";
import { cleanKey } from "@/lib/clean-key";
import { api, ApiError, errorText, unanswered, type PlatformAccount, type Platform } from "@/lib/api";
import { boxNote, clearMarks, emptier, markBox } from "@/lib/boxes";
import { useFailure } from "@/lib/failure";
import { usePress, type Place } from "@/lib/press";
import { intoView } from "@/lib/focus";
import { announce } from "@/lib/announce";
import { draft, editDraft, useKept } from "@/lib/drafts";

const UNREACHED = "Could not reach the server. Check your connection, then try again.";

/** What a person does at the vendor and the boxes one platform asks for, drawn from what the server says, so a platform added there needs nothing here. */
function Fields({ platform , above, keeps }: { platform: Platform ; above?: { key: string; node: ReactNode }; keeps?: boolean }) {
  const hints = useId();
  const link = platform.link;
  // what is typed in the box the vendor's page is addressed with
  const [held, setHeld] = useState("");
  return (
    <>
      {platform.steps?.length ? (
        <ol className="small under">
          {platform.steps.map((step) => (
            <li key={step}>{step}</li>
          ))}
        </ol>
      ) : null}
      {platform.fields.map((f) => (
        <div className="field-box" key={f.key}>
          {above?.key === f.key ? above.node : null}
          <label className="field">
            {f.label}
            {boxNote(f, keeps)}
            <input
              type={f.secret ? "password" : "text"}
              name={`field-${f.key}`}
              autoComplete="off"
              maxLength={4000}
              aria-describedby={f.hint ? `${hints}-${f.key}` : undefined}
              onChange={link?.field === f.key ? (e) => setHeld(e.target.value.trim()) : undefined}
            />
          </label>
          {f.hint ? (
            <p className="muted small" id={`${hints}-${f.key}`}>
              {f.hint}
            </p>
          ) : null}
          {link?.field === f.key ? (
            <p className="small">
              {held ? (
                <a href={link.url.replace("{value}", encodeURIComponent(held))} rel="noreferrer" target="_blank">
                  {link.text}
                </a>
              ) : (
                <span className="muted">
                  {link.text}: the link appears once {f.label} is typed.
                </span>
              )}
            </p>
          ) : null}
        </div>
      ))}
    </>
  );
}

/** `keeps` is a replace: a plain box left empty stays as the server holds it. A secret is always typed again. */
function typed(form: HTMLFormElement, platform: Platform, keeps: boolean) {
  const filled = new FormData(form);
  const values: Record<string, string> = {};
  const missing: Platform["fields"] = [];
  for (const f of platform.fields) {
    const raw = String(filled.get(`field-${f.key}`) ?? "");
    const value = f.secret ? cleanKey(raw) : raw.trim();
    if (value) values[f.key] = value;
    else if (!f.optional && (f.secret || !keeps)) missing.push(f);
  }
  return { values, missing };
}

/** The box the server says the refusal is about. Where it names none, none is marked: a guess would send the person to retype what was right. */
function markRefused(form: HTMLFormElement, err: unknown, at: string) {
  if (!(err instanceof ApiError) || err.status !== 422) return;
  for (const key of err.fields) if (markBox(form, `field-${key}`, answerId(at))) return;
}

/** Every platform the server can read besides Shopify: connect one, give it a new token, or disconnect it. */
export function PlatformSection({ connections, canKeep, onChanged }: { connections: PlatformAccount[]; canKeep: boolean; onChanged: () => Promise<unknown> }) {
  const [platforms, setPlatforms] = useState(null as Platform[] | null);
  const [chosen, setChosen] = useKept("platform-chosen", "");
  const [gap, setGap] = useState("");
  const [unread, setUnread] = useFailure();
  // each answer is said beside the form or button that was pressed
  const { answer, setAnswer, press } = usePress(async () => undefined);
  const busy = answer?.doing ? true : undefined;

  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let live = true;
    api.platforms().then(
      (answer) => {
        if (!live) return;
        setPlatforms(answer.platforms.filter((p) => p.platform !== "shopify"));
        setUnread(null);
      },
      (err) => live && setUnread(errorText(err, UNREACHED), attempt > 0),
    );
    return () => {
      live = false;
    };
  }, [attempt, setUnread]);

  const named = (id: string) => platforms?.find((p) => p.platform === id)?.label ?? id;
  const picked = platforms?.find((p) => p.platform === chosen) ?? null;

  /** One change, then the list read again; `lost` is what to say when no answer came, since it may have been made. */
  function change(at: string, form: HTMLFormElement | null, what: string, run: () => Promise<string>, lost: string, mark?: (err: unknown) => void, place?: Place) {
    void press(
      at,
      form,
      what,
      async () => {
        try {
          const said = await run();
          await onChanged();
          return said;
        } catch (err) {
          if (unanswered(err)) await onChanged();
          throw err;
        }
      },
      (err) => {
        mark?.(err);
        return unanswered(err) ? lost : undefined;
      },
      place,
    );
  }

  /** What is typed, or nothing after saying which boxes are empty. */
  function filled(form: HTMLFormElement, platform: Platform, at: string) {
    const { values, missing } = typed(form, platform, at !== "new");
    if (!missing.length) return values;
    clearMarks(form);
    // on the connect form the sentence goes right above the first empty box: under the form it was below a phone's window
    const where = at === "new" ? "new-box" : at;
    const words = `Give ${missing.map((f) => f.label).join(", ")}.`;
    // the same sentence again is the same line on screen, which is not read out a second time by itself
    if (answer?.at === where && answer.error === words) announce(words);
    setAnswer({ at: where, error: words });
    markBox(form, `field-${missing[0].key}`, answerId(where));
    if (at !== "new") return;
    setGap(missing[0].key);
    requestAnimationFrame(() => intoView(document.getElementById(answerId(where))));
  }

  function connect(event: FormEvent<HTMLFormElement>, platform: Platform) {
    event.preventDefault();
    const form = event.currentTarget;
    const values = filled(form, platform, "new");
    if (!values) return;
    const name = String(new FormData(form).get("name") ?? "").trim();
    change(
      "new",
      form,
      "Checking with the platform",
      async () => {
        const empty = emptier(form);
        const answer = await api.connectPlatform(platform.platform, values, name);
        empty();
        return `${platform.label} account ${answer.account} is connected. Its first read starts within a few minutes.${answer.notice ? ` ${answer.notice}` : ""}`;
      },
      "No answer came back, so the account may be connected. Check the list before trying again.",
      (err) => markRefused(form, err, "new"),
    );
  }

  function replace(event: FormEvent<HTMLFormElement>, platform: Platform, connection: PlatformAccount) {
    event.preventDefault();
    const form = event.currentTarget;
    const at = `account:${connection.id}`;
    const values = filled(form, platform, at);
    if (!values) return;
    const moved: [true?] = new FormData(form).get("same_store") === null ? [] : [true];
    change(
      at,
      form,
      "Checking with the platform",
      async () => {
        const empty = emptier(form);
        const answer = await api.replaceCredentials(connection.id, values, ...moved);
        empty();
        return `The credentials of ${connection.account} are replaced, and it is due to be read now.${answer.notice ? ` ${answer.notice}` : ""}`;
      },
      "No answer came back, so the credentials may have been saved. Press Sync now on the dashboard to see.",
      (err) => markRefused(form, err, at),
    );
  }

  function disconnect(connection: PlatformAccount, place: number, remove = false) {
    change(
      `account:${connection.id}`,
      null,
      "Disconnecting",
      async () => {
        const answer = await (remove ? api.removeStore : api.disconnectStore)(connection.id);
        return answer.figures_kept ? `${connection.account} is disconnected. Its saved figures are kept.` : `${connection.account} is removed.`;
      },
      "No answer came back. Check in the list whether it is still connected.",
      undefined,
      { list: "accounts", place },
    );
  }

  const listed = withGap(connections, "accounts", (c) => `account:${c.id}`, answer);

  return (
    <section data-focus-home aria-labelledby="platform-heading">
      <h2 id="platform-heading">Connect another platform</h2>
      {listed.length > 0 ? (
        <ul className="signing-list" aria-label="Connected accounts">
          {listed.map((c, i) => {
            if (!c) {
              return (
                <li key="gone">
                  <Answer answer={answer} at={answer?.at ?? ""} />
                </li>
              );
            }
            const platform = platforms?.find((p) => p.platform === c.platform);
            return (
              <li key={c.id}>
                <strong>{c.name ?? c.account}</strong> ({named(c.platform)}
                {c.name ? `, ${c.account}` : ""})
                {c.notice ? <p className="notice small">{c.notice}</p> : null}
                {platform && canKeep ? (
                  <details className="ask">
                    <summary aria-label={`Update credentials of ${c.account}`}>Update credentials</summary>
                    <form ref={editDraft(`replace-${c.id}`)} className="signing-form" onSubmit={(e) => replace(e, platform, c)} noValidate>
                      <Fields platform={platform} keeps />
                      {platform.movable ? (
                        <label className="check small">
                          <input type="checkbox" name="same_store" /> This is the same store at a new address
                        </label>
                      ) : null}
                      <button type="submit" className="primary" aria-disabled={busy}>
                        Save credentials
                      </button>
                    </form>
                  </details>
                ) : null}
                <details className="ask">
                  <summary aria-label={`Disconnect ${c.account}`}>Disconnect</summary>
                  <p>Syncing stops and the credentials are removed. Figures already saved are kept.</p>
                  {platform?.movable ? <p className="muted small">Moved to a new address? Use Update credentials instead: connected again as a new account, its days are counted twice.</p> : null}
                  <button type="button" className="linkish" aria-disabled={busy} aria-label={`Yes, disconnect it: ${c.account}`} onClick={() => disconnect(c, i)}>
                    Yes, disconnect it
                  </button>
                  <p>Connected by mistake? Its figures can be deleted too. They leave the dashboard and the exports and cannot be brought back.</p>
                  <button type="button" className="linkish" aria-disabled={busy} aria-label={`Disconnect and delete its figures: ${c.account}`} onClick={() => disconnect(c, i, true)}>
                    Disconnect and delete its figures
                  </button>
                </details>
                <Answer answer={answer} at={`account:${c.id}`} />
              </li>
            );
          })}
        </ul>
      ) : null}
      {canKeep && platforms ? (
        <>
          <label className="field">
            Platform
            <select
              value={chosen}
              onChange={(e) => {
                setChosen(e.target.value);
                setAnswer(null);
              }}
            >
              <option value="">Choose a platform</option>
              {platforms.map((p) => (
                <option key={p.platform} value={p.platform}>
                  {p.label}
                </option>
              ))}
            </select>
          </label>
          {picked ? (
            <form key={picked.platform} ref={draft(`platform-${picked.platform}`)} className="signing-form" onSubmit={(e) => connect(e, picked)} noValidate>
              <Fields platform={picked} above={{ key: gap, node: <Answer answer={answer} at="new-box" /> }} />
              <label className="field">
                Name (optional)
                <input type="text" name="name" autoComplete="off" maxLength={120} />
              </label>
              <button type="submit" className="primary" aria-disabled={busy}>
                Connect account
              </button>
            </form>
          ) : null}
          <Answer answer={answer} at="new" />
        </>
      ) : null}
      {canKeep ? null : <p className="muted">This server cannot keep tokens yet.</p>}
      {unread ? (
        <div className="error" role="alert">
          {unread}{" "}
          <button type="button" className="linkish" aria-label="Try again to load the platforms" onClick={() => setAttempt((n) => n + 1)}>
            Try again
          </button>
        </div>
      ) : null}
    </section>
  );
}
