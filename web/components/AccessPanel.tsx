"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { KeyGate } from "@/components/KeyGate";
import { Waiting } from "@/components/Waiting";
import { useAccount, type Account } from "@/lib/account";
import { announce } from "@/lib/announce";
import { ApiError, api, errorText, unanswered, type Access, type AccessKey } from "@/lib/api";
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
type Field = "label" | "shop" | "token" | "client" | "slug" | "agency";
type Problem = { field: Field; text: string };

/** A box with the sentence that refuses it written under it and tied to it. */
function Box({ name, text, problem, children }: { name: Field; text: string; problem: Problem | null; children: (marks: object) => ReactNode }) {
  const wrong = problem?.field === name;
  return (
    <div className="field-box">
      <label className="field">
        {text}
        {children(wrong ? { "aria-invalid": true, "aria-describedby": `access-problem-${name}` } : {})}
      </label>
      {wrong ? (
        <p id={`access-problem-${name}`} className="bad small" role="alert">
          {problem.text}
        </p>
      ) : null}
    </div>
  );
}

/** Said to a viewer or operator key: asking again cannot change it, so no Try again is offered beside it. */
const ADMIN_ONLY = "Only an admin key manages access. Sign in with one.";

export function AccessPanel() {
  const [apiKey, setApiKey] = useState(null as string | null);
  const [data, setData] = useState(null as Access | null);
  const [error, setError] = useState(null as string | null);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(false);
  const [made, setMade] = useState(null as Made | null);
  const [client, setClient] = useState(null as Made | null);
  const [connected, setConnected] = useState("");
  const [problem, setProblem] = useState(null as Problem | null);
  const account = useAccount(apiKey, checkKey, data);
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
      // a list already read stays, with what was made just now, unless the server says this key may no longer see it
      if (err instanceof ApiError && (err.status === 401 || err.status === 403)) setData(null);
      setError(err instanceof ApiError && err.status === 403 ? ADMIN_ONLY : errorText(err, UNREACHED));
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
      setProblem(null);
      void load();
    },
    [load],
  );

  useEffect(() => {
    keyChanged(window.localStorage.getItem("apiKey"));
  }, [keyChanged]);

  /** The page's facts read again without clearing anything on it. False when they could not be read. */
  async function readAgain(): Promise<boolean> {
    const mine = ++latest.current;
    try {
      const answer = await api.access();
      if (mine === latest.current) setData(answer);
      return true;
    } catch {
      return false;
    }
  }

  /** One change at a time: run it, then read the page's facts again. `lost` is what to say when nobody knows whether it happened. */
  async function change(run: () => Promise<void>, lost: string) {
    if (busy) return;
    setBusy(true);
    setError(null);
    setProblem(null);
    try {
      await run();
      if (!(await readAgain())) setError("Done, but the list could not be read again. Press Try again.");
    } catch (err) {
      if (unanswered(err)) {
        await readAgain();
        setError(lost);
      } else setError(errorText(err, UNREACHED));
    } finally {
      setBusy(false);
    }
  }

  function fields(event: FormEvent<HTMLFormElement>, ...names: Field[]): string[] {
    event.preventDefault();
    const filled = new FormData(event.currentTarget);
    return names.map((name) => String(filled.get(name) ?? "").trim());
  }

  /** Put the person back in the box that is wrong; its sentence is read with it. */
  function refuse(form: HTMLFormElement, field: Field, text: string) {
    setError(null);
    setProblem({ field, text });
    (form.elements.namedItem(field) as HTMLInputElement | null)?.focus();
  }

  function makeKey(event: FormEvent<HTMLFormElement>) {
    const form = event.currentTarget;
    const [label] = fields(event, "label");
    const role = String(new FormData(form).get("role") ?? "viewer");
    if (!label) return refuse(form, "label", "Say who the key is for.");
    void change(async () => {
      const answer = await api.createKey(label, role);
      setMade({ who: answer.label, key: answer.key, portal: data?.portal_url ?? null });
      form.reset();
      announce(`Key made for ${answer.label}. Copy it now.`);
    }, "No answer came back, so the key may have been made. If it is in the list, revoke it: its value cannot be shown again.");
  }

  function connect(event: FormEvent<HTMLFormElement>) {
    const form = event.currentTarget;
    const [shop, token, name] = [...fields(event, "shop", "token"), String(new FormData(form).get("name") ?? "").trim()];
    if (!shop) return refuse(form, "shop", "Give the store's myshopify.com address.");
    if (token.length < 8) return refuse(form, "token", "Paste the whole access token.");
    void change(async () => {
      const answer = await api.connectStore(shop, token, name);
      form.reset();
      setConnected(answer.shop);
      announce(`${answer.shop} is connected.`);
    }, "No answer came back, so the store may be connected. Check the connections on the dashboard before trying again.");
  }

  function addClient(event: FormEvent<HTMLFormElement>) {
    const form = event.currentTarget;
    const [name, slug, agency] = fields(event, "client", "slug", "agency");
    if (!name) return refuse(form, "client", "Type the client's name.");
    if (!slug) return refuse(form, "slug", "Give the client a short name.");
    if (!agency) return refuse(form, "agency", "Paste the agency key.");
    void change(async () => {
      const answer = await api.addClient(name, slug, agency);
      setClient({ who: answer.name, key: answer.key, portal: answer.portal_url });
      form.reset();
      announce(`${answer.name} is added. Copy its admin key now.`);
    }, "No answer came back, so the client may have been added. The same short name is then refused.");
  }

  return (
    <>
      <KeyGate onSet={keyChanged} next="Make a key, connect a store or add a client." account={account} />

      {error ? (
        <div className="error">
          <span role="alert">{error}</span>
          {error === ADMIN_ONLY ? null : (
            <button type="button" className="linkish" onClick={() => void load()}>
              Try again
            </button>
          )}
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
                          }, "No answer came back. Check in the list whether the key is revoked.")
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
              <Box name="label" text="Who the key is for" problem={problem}>
                {(marks) => <input type="text" name="label" autoComplete="off" maxLength={80} {...marks} />}
              </Box>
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
                  <Box name="shop" text="Store address" problem={problem}>
                    {(marks) => <input type="text" name="shop" autoComplete="off" placeholder="example.myshopify.com" maxLength={200} {...marks} />}
                  </Box>
                  <Box name="token" text="Access token" problem={problem}>
                    {(marks) => <input type="password" name="token" autoComplete="off" maxLength={500} {...marks} />}
                  </Box>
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
                  <Box name="client" text={"Client's name"} problem={problem}>
                    {(marks) => <input type="text" name="client" autoComplete="off" maxLength={120} {...marks} />}
                  </Box>
                  <Box name="slug" text="Short name" problem={problem}>
                    {(marks) => <input type="text" name="slug" autoComplete="off" maxLength={63} {...marks} />}
                  </Box>
                  <Box name="agency" text="Agency key" problem={problem}>
                    {(marks) => <input type="password" name="agency" autoComplete="off" maxLength={200} {...marks} />}
                  </Box>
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
