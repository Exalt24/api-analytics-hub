"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { KeyGate } from "@/components/KeyGate";
import { Waiting } from "@/components/Waiting";
import { useAccount, type Account } from "@/lib/account";
import { announce } from "@/lib/announce";
import { ApiError, api, errorText, type Access, type AccessKey } from "@/lib/api";
import { utcStamp } from "@/lib/messages";

const UNREACHED = "Could not reach the server. Check your connection, then try again.";
const ROLES = { viewer: "Viewer: reads and signs", operator: "Operator: also runs syncs and reports", admin: "Admin: also manages access" };
const ROLE_NAME: Record<AccessKey["role"], string> = { viewer: "Viewer", operator: "Operator", admin: "Admin", collector: "Collector" };

async function checkKey(): Promise<Account> {
  try {
    const me = await api.me();
    return { state: "ok", role: me.role, name: me.account, slug: me.slug };
  } catch (err) {
    return err instanceof ApiError && (err.status === 401 || err.status === 403) ? { state: "refused" } : { state: "unchecked" };
  }
}

/** Text that is shown to be passed on: selectable, with a button that copies it. */
function Copyable({ text, label }: { text: string; label: string }) {
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      announce("Copied.");
    } catch {
      announce("Copy failed. Select the text and copy it.");
    }
  };
  return (
    <span className="client-link access-made">
      <code>{text}</code>{" "}
      <button type="button" className="linkish" aria-label={label} onClick={() => void copy()}>
        Copy
      </button>
    </span>
  );
}

type Made = { who: string; key: string; portal: string | null };

export function AccessPanel() {
  const [apiKey, setApiKey] = useState(null as string | null);
  const [data, setData] = useState(null as Access | null);
  const [error, setError] = useState(null as string | null);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(false);
  const [made, setMade] = useState(null as Made | null);
  const [client, setClient] = useState(null as Made | null);
  const [connected, setConnected] = useState("");
  const account = useAccount(apiKey, checkKey);
  // an answer for an earlier key is dropped
  const latest = useRef(0);

  const load = useCallback(async () => {
    const mine = ++latest.current;
    if (!window.localStorage.getItem("apiKey")) {
      setData(null);
      setLoading(false);
      return;
    }
    setError(null);
    setLoading(true);
    try {
      const answer = await api.access();
      if (mine === latest.current) setData(answer);
    } catch (err) {
      if (mine !== latest.current) return;
      setData(null);
      setError(err instanceof ApiError && err.status === 403 ? "Only an admin key manages access. Sign in with one." : errorText(err, UNREACHED));
    } finally {
      if (mine === latest.current) setLoading(false);
    }
  }, []);

  const keyChanged = useCallback(
    (key: string | null) => {
      setApiKey(key);
      setData(null);
      setMade(null);
      setClient(null);
      setConnected("");
      setError(null);
      void load();
    },
    [load],
  );

  useEffect(() => {
    keyChanged(window.localStorage.getItem("apiKey"));
  }, [keyChanged]);

  /** One change at a time: run it, then read the page's facts again. */
  async function change(run: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await run();
      await load();
    } catch (err) {
      setError(errorText(err, UNREACHED));
    } finally {
      setBusy(false);
    }
  }

  function fields(event: FormEvent<HTMLFormElement>, ...names: string[]): string[] {
    event.preventDefault();
    const filled = new FormData(event.currentTarget);
    return names.map((name) => String(filled.get(name) ?? "").trim());
  }

  function makeKey(event: FormEvent<HTMLFormElement>) {
    const form = event.currentTarget;
    const [label, role] = fields(event, "label", "role");
    if (!label) return setError("Say who the key is for.");
    void change(async () => {
      const answer = await api.createKey(label, role);
      setMade({ who: answer.label, key: answer.key, portal: data?.portal_url ?? null });
      form.reset();
      announce(`Key made for ${answer.label}. Copy it now.`);
    });
  }

  function connect(event: FormEvent<HTMLFormElement>) {
    const form = event.currentTarget;
    const [shop, token, name] = fields(event, "shop", "token", "name");
    if (!shop) return setError("Give the store's myshopify.com address.");
    if (token.length < 8) return setError("Paste the whole access token.");
    void change(async () => {
      const answer = await api.connectStore(shop, token, name);
      form.reset();
      setConnected(answer.shop);
      announce(`${answer.shop} is connected.`);
    });
  }

  function addClient(event: FormEvent<HTMLFormElement>) {
    const form = event.currentTarget;
    const [name, slug, agency] = fields(event, "client", "slug", "agency");
    if (!name || !slug || !agency) return setError("Fill in all three boxes to add a client.");
    void change(async () => {
      const answer = await api.addClient(name, slug, agency);
      setClient({ who: answer.name, key: answer.key, portal: answer.portal_url });
      form.reset();
      announce(`${answer.name} is added. Copy its admin key now.`);
    });
  }

  return (
    <>
      <KeyGate onSet={keyChanged} next="Make a key, connect a store or add a client." account={account} />

      {error ? (
        <div className="error">
          <span role="alert">{error}</span>
          <button type="button" className="linkish" onClick={() => void load()}>
            Try again
          </button>
        </div>
      ) : null}
      {apiKey && loading && !data ? <Waiting what="Loading" /> : null}

      {apiKey && data ? (
        <>
          <section data-focus-home aria-labelledby="keys-heading">
            <h2 id="keys-heading">Keys</h2>
            {data.portal_url ? (
              <p>
                Clients sign in at <Copyable text={data.portal_url} label="Copy the portal address" />
              </p>
            ) : (
              <p className="muted small">Client portals are not set up on this server.</p>
            )}
            <ul className="signing-list">
              {data.keys.map((k) => (
                <li key={k.id}>
                  <strong>{k.label}</strong> ({ROLE_NAME[k.role]}){k.current ? ", the key you are using" : ""}
                  <div className="muted small">
                    Made {utcStamp(k.created_at)}.{k.revoked_at ? ` Revoked ${utcStamp(k.revoked_at)}.` : ""}
                  </div>
                  {!k.current && !k.revoked_at ? (
                    <details className="ask">
                      <summary aria-label={`Revoke the key of ${k.label}`}>Revoke</summary>
                      <p>This key stops working. This cannot be undone.</p>
                      <button
                        type="button"
                        className="linkish"
                        aria-disabled={busy || undefined}
                        onClick={() =>
                          void change(async () => {
                            await api.revokeKey(k.id);
                            announce(`The key of ${k.label} is revoked.`);
                          })
                        }
                      >
                        Yes, revoke it
                      </button>
                    </details>
                  ) : null}
                </li>
              ))}
            </ul>
            <form className="signing-form" onSubmit={makeKey} noValidate>
              <label className="field">
                Who the key is for
                <input type="text" name="label" autoComplete="off" maxLength={80} />
              </label>
              <label className="field">
                Role
                <select name="role" defaultValue="viewer">
                  {Object.entries(ROLES).map(([value, text]) => (
                    <option key={value} value={value}>
                      {text}
                    </option>
                  ))}
                </select>
              </label>
              <button type="submit" className="primary" aria-disabled={busy || undefined}>
                Make key
              </button>
            </form>
            {made ? (
              <div className="ok-note">
                <span>Key for {made.who}. Copy it now, it is shown once.</span>
                <Copyable text={made.key} label="Copy the new key" />
              </div>
            ) : null}
          </section>

          <section data-focus-home aria-labelledby="store-heading">
            <h2 id="store-heading">Connect a store</h2>
            {data.can_connect_store ? (
              <>
                <form className="signing-form" onSubmit={connect} noValidate>
                  <label className="field">
                    Store address
                    <input type="text" name="shop" autoComplete="off" placeholder="example.myshopify.com" maxLength={200} />
                  </label>
                  <label className="field">
                    Access token
                    <input type="password" name="token" autoComplete="off" maxLength={500} />
                  </label>
                  <label className="field">
                    Name (optional)
                    <input type="text" name="name" autoComplete="off" maxLength={120} />
                  </label>
                  <button type="submit" className="primary" aria-disabled={busy || undefined}>
                    Connect store
                  </button>
                </form>
                <p className="muted small">After connecting, press Sync now on the dashboard.</p>
                {connected ? <p className="ok-note">{connected} is connected.</p> : null}
              </>
            ) : (
              // COPY-OK: the setting's own name, for whoever runs the server
              <p className="muted">This server cannot keep store tokens. Its owner sets CREDENTIAL_KEYS.</p>
            )}
          </section>

          <section data-focus-home aria-labelledby="client-heading">
            <h2 id="client-heading">Add a client</h2>
            {data.can_add_client ? (
              <>
                <form className="signing-form" onSubmit={addClient} noValidate>
                  <label className="field">
                    Client&apos;s name
                    <input type="text" name="client" autoComplete="off" maxLength={120} />
                  </label>
                  <label className="field">
                    Short name
                    <input type="text" name="slug" autoComplete="off" maxLength={63} />
                  </label>
                  <label className="field">
                    Agency key
                    <input type="password" name="agency" autoComplete="off" maxLength={200} />
                  </label>
                  <button type="submit" className="primary" aria-disabled={busy || undefined}>
                    Add client
                  </button>
                </form>
                {client ? (
                  <div className="ok-note">
                    <span>{client.who} is added. Copy its admin key now, it is shown once.</span>
                    <Copyable text={client.key} label="Copy the client's admin key" />
                    {client.portal ? <Copyable text={client.portal} label="Copy the client's portal address" /> : null}
                  </div>
                ) : null}
              </>
            ) : (
              // COPY-OK: the setting's own name, for whoever runs the server
              <p className="muted">Adding a client is switched off. The server&apos;s owner sets AGENCY_KEY.</p>
            )}
          </section>
        </>
      ) : null}
    </>
  );
}
