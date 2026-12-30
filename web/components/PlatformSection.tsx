"use client";

import { useEffect, useState, type FormEvent } from "react";
import { Waiting } from "@/components/Waiting";
import { announce } from "@/lib/announce";
import { cleanKey } from "@/lib/clean-key";
import { api, errorText, unanswered, type PlatformAccount, type Platform } from "@/lib/api";

const UNREACHED = "Could not reach the server. Check your connection, then try again.";

/** The boxes one platform asks for, drawn from what the server says, so a platform added there needs nothing here. */
function Fields({ platform }: { platform: Platform }) {
  return (
    <>
      {platform.fields.map((f) => (
        <div className="field-box" key={f.key}>
          <label className="field">
            {f.label}
            {f.optional ? " (optional)" : ""}
            <input type={f.secret ? "password" : "text"} name={`field-${f.key}`} autoComplete="off" maxLength={4000} />
          </label>
          {f.hint ? <p className="muted small">{f.hint}</p> : null}
        </div>
      ))}
    </>
  );
}

function typed(form: HTMLFormElement, platform: Platform): { values: Record<string, string>; missing: string[] } {
  const filled = new FormData(form);
  const values: Record<string, string> = {};
  const missing: string[] = [];
  for (const f of platform.fields) {
    const raw = String(filled.get(`field-${f.key}`) ?? "");
    const value = f.secret ? cleanKey(raw) : raw.trim();
    if (value) values[f.key] = value;
    else if (!f.optional) missing.push(f.label);
  }
  return { values, missing };
}

/** Every platform the server can read besides Shopify: connect one, give it a new token, or disconnect it. */
export function PlatformSection({ connections, canKeep, onChanged }: { connections: PlatformAccount[]; canKeep: boolean; onChanged: () => Promise<unknown> }) {
  const [platforms, setPlatforms] = useState(null as Platform[] | null);
  const [chosen, setChosen] = useState("");
  const [doing, setDoing] = useState("");
  const [error, setError] = useState(null as string | null);
  const [done, setDone] = useState("");

  useEffect(() => {
    let live = true;
    api.platforms().then(
      (answer) => live && setPlatforms(answer.platforms.filter((p) => p.platform !== "shopify")),
      (err) => live && setError(errorText(err, UNREACHED)),
    );
    return () => {
      live = false;
    };
  }, []);

  const named = (id: string) => platforms?.find((p) => p.platform === id)?.label ?? id;
  const picked = platforms?.find((p) => p.platform === chosen) ?? null;

  async function change(what: string, run: () => Promise<string>, lost: string) {
    if (doing) return;
    setDoing(what);
    setError(null);
    setDone("");
    try {
      const said = await run();
      setDone(said);
      announce(said);
      await onChanged();
    } catch (err) {
      if (unanswered(err)) {
        await onChanged();
        setError(lost);
      } else setError(errorText(err, UNREACHED));
    } finally {
      setDoing("");
    }
  }

  function connect(event: FormEvent<HTMLFormElement>, platform: Platform) {
    event.preventDefault();
    const form = event.currentTarget;
    const { values, missing } = typed(form, platform);
    if (missing.length) return setError(`Give ${missing.join(", ")}.`);
    const name = String(new FormData(form).get("name") ?? "").trim();
    void change(
      "Checking with the platform",
      async () => {
        const answer = await api.connectPlatform(platform.platform, values, name);
        form.reset();
        return `${platform.label} account ${answer.account} is connected. Its first read starts within a few minutes.`;
      },
      "No answer came back, so the account may be connected. Check the list before trying again.",
    );
  }

  function replace(event: FormEvent<HTMLFormElement>, platform: Platform, connection: PlatformAccount) {
    event.preventDefault();
    const form = event.currentTarget;
    const { values, missing } = typed(form, platform);
    if (missing.length) return setError(`Give ${missing.join(", ")}.`);
    void change(
      "Checking with the platform",
      async () => {
        await api.replaceCredentials(connection.id, values);
        form.reset();
        return `The credentials of ${connection.account} are replaced, and it is due to be read now.`;
      },
      "No answer came back, so the credentials may have been saved. Press Sync now on the dashboard to see.",
    );
  }

  function disconnect(connection: PlatformAccount) {
    void change(
      "Disconnecting",
      async () => {
        const answer = await api.disconnectStore(connection.id);
        return answer.figures_kept ? `${connection.account} is disconnected. Its saved figures are kept.` : `${connection.account} is removed.`;
      },
      "No answer came back. Check in the list whether it is still connected.",
    );
  }

  return (
    <section data-focus-home aria-labelledby="platform-heading">
      <h2 id="platform-heading">Connect another platform</h2>
      {connections.length > 0 ? (
        <ul className="signing-list" aria-label="Connected accounts">
          {connections.map((c) => {
            const platform = platforms?.find((p) => p.platform === c.platform);
            return (
              <li key={c.id}>
                <strong>{c.name ?? c.account}</strong> ({named(c.platform)}
                {c.name ? `, ${c.account}` : ""})
                {platform && canKeep ? (
                  <details className="ask">
                    <summary aria-label={`Update credentials of ${c.account}`}>Update credentials</summary>
                    <form className="signing-form" onSubmit={(e) => replace(e, platform, c)} noValidate>
                      <Fields platform={platform} />
                      <button type="submit" className="primary" aria-disabled={doing !== "" || undefined}>
                        Save credentials
                      </button>
                    </form>
                  </details>
                ) : null}
                <details className="ask">
                  <summary aria-label={`Disconnect ${c.account}`}>Disconnect</summary>
                  <p>Syncing stops and the credentials are removed. Figures already saved are kept.</p>
                  <button type="button" className="linkish" aria-disabled={doing !== "" || undefined} onClick={() => disconnect(c)}>
                    Yes, disconnect it
                  </button>
                </details>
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
                setError(null);
                setDone("");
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
              <button type="submit" className="primary" aria-disabled={doing !== "" || undefined}>
                Connect account
              </button>
            </form>
          ) : null}
        </>
      ) : null}
      {canKeep ? null : <p className="muted">This server cannot keep tokens yet.</p>}
      {doing ? <Waiting what={doing} /> : null}
      {error ? (
        <div className="error" role="alert">
          {error}
        </div>
      ) : null}
      {done ? <p className="ok-note">{done}</p> : null}
    </section>
  );
}
