"use client";

import { useEffect, useId, useState, type FormEvent } from "react";
import { Answer, answerId, withGap } from "@/components/Answer";
import { cleanKey } from "@/lib/clean-key";
import { api, ApiError, errorText, unanswered, type PlatformAccount, type Platform } from "@/lib/api";
import { clearMarks, emptier, markBox } from "@/lib/boxes";
import { usePress, type Place } from "@/lib/press";

const UNREACHED = "Could not reach the server. Check your connection, then try again.";

/** What a person does at the vendor and the boxes one platform asks for, drawn from what the server says, so a platform added there needs nothing here. */
function Fields({ platform }: { platform: Platform }) {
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
          <label className="field">
            {f.label}
            {f.optional ? " (optional)" : ""}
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

function typed(form: HTMLFormElement, platform: Platform) {
  const filled = new FormData(form);
  const values: Record<string, string> = {};
  const missing: Platform["fields"] = [];
  for (const f of platform.fields) {
    const raw = String(filled.get(`field-${f.key}`) ?? "");
    const value = f.secret ? cleanKey(raw) : raw.trim();
    if (value) values[f.key] = value;
    else if (!f.optional) missing.push(f);
  }
  return { values, missing };
}

/** The box the platform or the server turned down: the one it names, or else the first secret, which is the one to paste again. */
function markRefused(form: HTMLFormElement, platform: Platform, err: unknown, at: string) {
  if (!(err instanceof ApiError) || err.status !== 422) return;
  const named = err.fields.length ? err.fields : platform.fields.filter((f) => f.secret).map((f) => f.key);
  for (const key of named) if (markBox(form, `field-${key}`, answerId(at))) return;
}

/** Every platform the server can read besides Shopify: connect one, give it a new token, or disconnect it. */
export function PlatformSection({ connections, canKeep, onChanged }: { connections: PlatformAccount[]; canKeep: boolean; onChanged: () => Promise<unknown> }) {
  const [platforms, setPlatforms] = useState(null as Platform[] | null);
  const [chosen, setChosen] = useState("");
  const [unread, setUnread] = useState(null as string | null);
  // each answer is said beside the form or button that was pressed
  const { answer, setAnswer, press } = usePress(async () => undefined);
  const busy = answer?.doing ? true : undefined;

  useEffect(() => {
    let live = true;
    api.platforms().then(
      (answer) => live && setPlatforms(answer.platforms.filter((p) => p.platform !== "shopify")),
      (err) => live && setUnread(errorText(err, UNREACHED)),
    );
    return () => {
      live = false;
    };
  }, []);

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
    const { values, missing } = typed(form, platform);
    if (!missing.length) return values;
    clearMarks(form);
    setAnswer({ at, error: `Give ${missing.map((f) => f.label).join(", ")}.` });
    markBox(form, `field-${missing[0].key}`, answerId(at));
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
      (err) => markRefused(form, platform, err, "new"),
    );
  }

  function replace(event: FormEvent<HTMLFormElement>, platform: Platform, connection: PlatformAccount) {
    event.preventDefault();
    const form = event.currentTarget;
    const at = `account:${connection.id}`;
    const values = filled(form, platform, at);
    if (!values) return;
    change(
      at,
      form,
      "Checking with the platform",
      async () => {
        const empty = emptier(form);
        const answer = await api.replaceCredentials(connection.id, values);
        empty();
        return `The credentials of ${connection.account} are replaced, and it is due to be read now.${answer.notice ? ` ${answer.notice}` : ""}`;
      },
      "No answer came back, so the credentials may have been saved. Press Sync now on the dashboard to see.",
      (err) => markRefused(form, platform, err, at),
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
                    <form className="signing-form" onSubmit={(e) => replace(e, platform, c)} noValidate>
                      <Fields platform={platform} />
                      <button type="submit" className="primary" aria-disabled={busy}>
                        Save credentials
                      </button>
                    </form>
                  </details>
                ) : null}
                <details className="ask">
                  <summary aria-label={`Disconnect ${c.account}`}>Disconnect</summary>
                  <p>Syncing stops and the credentials are removed. Figures already saved are kept.</p>
                  <button type="button" className="linkish" aria-disabled={busy} aria-label={`Yes, disconnect it: ${c.account}`} onClick={() => disconnect(c, i)}>
                    Yes, disconnect it
                  </button>
                  <p>Connected by mistake? Its figures can be deleted too. They leave the dashboard and the exports and cannot be brought back.</p>
                  <button type="button" className="linkish" aria-disabled={busy} aria-label={`Disconnect ${c.account} and delete its figures`} onClick={() => disconnect(c, i, true)}>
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
            <form key={picked.platform} className="signing-form" onSubmit={(e) => connect(e, picked)} noValidate>
              <Fields platform={picked} />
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
          {unread}
        </div>
      ) : null}
    </section>
  );
}
