"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { KeyGate } from "@/components/KeyGate";
import { CopyButton } from "@/components/CopyButton";
import { Waiting } from "@/components/Waiting";
import { MISSED } from "@/components/Answer";
import { PlatformSection } from "@/components/PlatformSection";
import { useAccount, type Account } from "@/lib/account";
import { announce } from "@/lib/announce";
import { cleanKey } from "@/lib/clean-key";
import { useFailure } from "@/lib/failure";
import { focusOn, holdPlace, intoView } from "@/lib/focus";
import { ApiError, api, errorText, unanswered, type Access, type AccessKey, type KeyLimits, type Store, type StoreSignIn } from "@/lib/api";
import { emptier } from "@/lib/boxes";
import { written } from "@/lib/press";
import { plural, shortDay, stopAfter, UNFINISHED_TIME, moment } from "@/lib/messages";
import { draft, dropDraft, redraft } from "@/lib/drafts";
import { useLateWrites } from "@/lib/late";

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

/** The store's open disputes, said where its disconnect is confirmed. */
function OpenDisputes({ dates }: { dates: (string | null)[] }) {
  if (dates.length === 0) return null;
  const one = dates.length === 1;
  const now = Date.now();
  const ahead = dates.filter((at): at is string => !!at && Date.parse(at) >= now).sort()[0];
  return (
    <p className="bad">
      {plural(dates.length, "payment dispute")} of this store still {one ? "waits" : "wait"} for evidence{ahead ? `, the first by ${shortDay(ahead)}` : ""}. {one ? "It leaves" : "They leave"} the dispute
      queue, so answer {one ? "it" : "them"} in the Shopify admin.
    </p>
  );
}

/** Text that is shown to be passed on: selectable, with a button that copies it. */
function Copyable({ text, label }: { text: string; label: string }) {
  return (
    <span className="client-link access-made">
      <code>{text}</code>{" "}
      <CopyButton text={text} label={label} done="Copied." failed="Copy failed. Select the text and copy it.">
        Copy
      </CopyButton>
    </span>
  );
}

/** `before`: the keys that were listed when this one was asked for, so that it can be told from them in a later list. */
type Made = { who: string; key: string; portal: string | null; before?: ReadonlySet<string>; again?: boolean; role?: string };
type Field = "label" | "stops_on" | "reports_from" | "shop" | "token" | "app_id" | "app_secret" | "app_refresh" | "client" | "slug" | "agency" | "lost_slug" | "lost_agency" | `replace-${string}`;
type Problem = { field: Field; text: string; time?: number };
type Part = "keys" | "store" | "client" | "stores";
/** Where the answer to a change is said (beside its form), and which box a refusal is about, when it is about one. */
type Where = { at: Part; form?: HTMLFormElement; box?: (refusal: ApiError) => Field | null };

/** A key's own limits in one line, or nothing when it has none. */
function limitsOf(k: AccessKey): string {
  const limits = [
    k.stops_on ? `works through ${k.stops_on}` : "",
    k.reports_from ? `reports from ${k.reports_from}` : "",
    k.downloads === false ? "no file downloads" : "",
  ].filter(Boolean);
  return limits.length ? ` Limits: ${limits.join(", ")}.` : "";
}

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
        <p key={problem.time} id={`access-problem-${name}`} className="bad small" role="alert">
          {problem.text}
        </p>
      ) : null}
    </div>
  );
}

/** The names of the four boxes a way into a store is typed into. */
type WayIn = { token: Field; id: Field; secret: Field; refresh: Field };
const NEW_STORE: WayIn = { token: "token", id: "app_id", secret: "app_secret", refresh: "app_refresh" };
const oldStore = (id: string): WayIn => ({ token: `replace-${id}`, id: `replace-id-${id}`, secret: `replace-secret-${id}`, refresh: `replace-refresh-${id}` });

function SignInBoxes({ names, token, problem }: { names: WayIn; token: string; problem: Problem | null }) {
  const secret = (name: Field, text: string) => (
    <Box name={name} text={text} problem={problem}>
      {(marks) => <input type="password" name={name} autoComplete="off" maxLength={500} {...marks} />}
    </Box>
  );
  return (
    <>
      {secret(names.token, token)}
      <fieldset className="way-in">
        <legend className="small">Or a Shopify Dev Dashboard app</legend>
        <p className="muted small">Leave the access token empty and give the app&apos;s client ID and client secret. The connection then renews itself.</p>
        <div className="signing-form">
          <Box name={names.id} text="Client ID" problem={problem}>
            {(marks) => <input type="text" name={names.id} autoComplete="off" maxLength={200} {...marks} />}
          </Box>
          {secret(names.secret, "Client secret")}
          {secret(names.refresh, "Refresh token (only for an expiring offline token)")}
        </div>
      </fieldset>
    </>
  );
}

/** What those boxes hold, as the server takes it, or else the box to go back to and why. */
function signInOf(form: HTMLFormElement, names: WayIn): { signIn: StoreSignIn } | { box: Field; text: string } {
  const filled = new FormData(form);
  const [access_token, client_id, client_secret, refresh_token] = [names.token, names.id, names.secret, names.refresh].map((name) => cleanKey(String(filled.get(name) ?? "")));
  if (client_id || client_secret || refresh_token) {
    if (!client_id) return { box: names.id, text: "Give the app's client ID too." };
    if (!client_secret) return { box: names.secret, text: "Give the app's client secret too." };
    return { signIn: { client_id, client_secret, ...(refresh_token ? { refresh_token } : {}) } };
  }
  if (!access_token) return { box: names.token, text: "Paste the whole access token. Or give a client ID and client secret instead." };
  if (access_token.length < 8) return { box: names.token, text: "Paste the whole access token." };
  return { signIn: { access_token } };
}

/** The box a refusal of the server is about, from its words, or null when it names none of the four. */
function signInBox(message: string, names: WayIn): Field | null {
  if (/not an access token|^give an access token/i.test(message)) return names.token;
  if (/not a refresh token/i.test(message)) return names.refresh;
  if (/not the client secret/i.test(message)) return names.secret;
  if (/no app has that client ID|same Shopify organisation/i.test(message)) return names.id;
  if (/client secret/i.test(message)) return names.secret;
  if (/client ID/i.test(message)) return names.id;
  if (/refresh token/i.test(message)) return names.refresh;
  return /access token/i.test(message) ? names.token : null;
}

/** Said to a viewer or operator key: asking again cannot change it, so no Try again is offered beside it. */
const ADMIN_ONLY = "Only an admin key manages access. Sign in with one.";

export function AccessPanel() {
  const [apiKey, setApiKey] = useState(null as string | null);
  const [data, setData] = useState(null as Access | null);
  const [error, setError] = useFailure();
  // what is being done, named while the reply is awaited
  const [doing, setDoing] = useState("");
  const busy = doing !== "";
  // counts the changes of key: an answer asked for with an earlier one is dropped, so one client's key is never shown under another's name
  const session = useRef(0);
  // the change on its way, told apart from another by its words and what was pressed or sent
  const running = useRef("");
  const refusals = useRef(0);
  const [loading, setLoading] = useState(false);
  const [made, setMade] = useState(null as Made | null);
  const [client, setClient] = useState(null as Made | null);
  const madeBox = useRef<HTMLDivElement>(null);
  const clientBox = useRef<HTMLDivElement>(null);
  useEffect(() => {
    // on Copy, which also brings it onto a phone's screen: copying twice loses nothing
    if (made) focusOn(madeBox.current?.querySelector("button"), true);
  }, [made]);
  useEffect(() => {
    // on Copy, which also brings it onto a phone's screen: copying twice loses nothing
    if (client) focusOn(clientBox.current?.querySelector("button"), true);
  }, [client]);
  // the list read again afterwards adds a row above the form: what is shown once is kept on the screen
  useEffect(() => {
    const on = document.activeElement;
    for (const box of [madeBox.current, clientBox.current]) if (box?.contains(on)) intoView(box);
  }, [data]);
  const [connected, setConnected] = useState("");
  const [replaced, setReplaced] = useState("");
  // what a disconnect did, said on the page as well as aloud: it can cancel a draft order
  const [gone, setGone] = useState("");
  const [problem, setProblem] = useState(null as Problem | null);
  // at: beside which form the error is said, or at the top of the page; retry: whether reading the list again could help
  const [place, setPlace] = useState({ at: null as Part | null, retry: true });
  const saidBox = useRef<HTMLDivElement>(null);
  useEffect(() => {
    // on a phone the form, and the button just pressed, can be a screen or more below the top
    if (error && place.at) intoView(saidBox.current);
  }, [error, place]);
  useEffect(() => {
    if (problem) intoView(document.getElementById(`access-problem-${problem.field}`));
  }, [problem]);
  const account = useAccount(apiKey, checkKey, data);
  // an answer for an earlier key is dropped
  const latest = useRef(0);

  // what a disconnect would take out of the dispute queue is read with the list, so that it is said before the press
  const [waiting, setWaiting] = useState([] as { connection_id: string; evidence_due_by: string | null }[]);
  const hasStores = !!data?.stores?.length;
  useEffect(() => {
    let current = true;
    setWaiting([]);
    if (hasStores)
      void Promise.resolve()
        .then(() => api.disputes())
        .then((desk) => current && setWaiting(desk.queue))
        // the disconnect works without it, and Operations says its own failures
        .catch(() => {});
    return () => {
      current = false;
    };
  }, [hasStores, apiKey]);

  /** `again` is a press of Try again: the sentence and its button stay where they are until the answer, so the keyboard is not thrown to the top. */
  const load = useCallback(async (again?: boolean) => {
    const mine = ++latest.current;
    if (!window.localStorage.getItem("apiKey")) {
      setData(null);
      setLoading(false);
      return;
    }
    if (!again) {
      setError(null);
      setPlace({ at: null, retry: true });
    }
    setLoading(true);
    try {
      const answer = await api.access();
      if (mine === latest.current) {
        setData(answer);
        if (again) setError(null);
      }
    } catch (err) {
      if (mine !== latest.current) return;
      // a list already read stays, with what was made just now, unless the server says this key may no longer see it
      if (err instanceof ApiError && (err.status === 401 || err.status === 403)) setData(null);
      setError(err instanceof ApiError && err.status === 403 ? ADMIN_ONLY : errorText(err, UNREACHED), again);
    } finally {
      if (mine === latest.current) setLoading(false);
    }
  }, [setError]);
  useLateWrites(load);

  const keyChanged = useCallback(
    (key: string | null) => {
      session.current += 1;
      setDoing("");
      setApiKey(key);
      setData(null);
      setMade(null);
      setClient(null);
      setConnected("");
      setGone("");
      setReplaced("");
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

  /** A form is told by what it holds, and a button without one by the row it is in. */
  const identity = (what: string, form?: HTMLFormElement) => what + (form ? written(form) : (document.activeElement?.closest("li")?.textContent ?? ""));

  /** One change at a time: run it, then read the page's facts again. `lost` is what to say when nobody knows whether it happened. */
  async function change(what: string, run: (here: () => boolean) => Promise<void>, lost: string, where?: Where) {
    if (busy) {
      // the same press twice is one press; anything else is answered, so that nobody takes it for done
      if (running.current !== identity(what, where?.form)) {
        setPlace({ at: where?.at ?? null, retry: false });
        setError(MISSED);
        announce(MISSED);
      }
      return;
    }
    running.current = identity(what, where?.form);
    const mine = session.current;
    const here = () => mine === session.current;
    const settle = holdPlace();
    setDoing(what);
    setError(null);
    setProblem(null);
    dropDraft(where?.form);
    try {
      await run(here);
      if (where?.form?.isConnected) redraft(where.form);
      if (here() && !(await readAgain()) && here()) {
        setPlace({ at: where?.at ?? null, retry: true });
        setError("Done, but the list could not be read again. Press Try again.");
      }
    } catch (err) {
      redraft(where?.form);
      if (!here()) return;
      if (unanswered(err)) {
        await readAgain();
        setPlace({ at: where?.at ?? null, retry: true });
        setError(lost);
      } else {
        const box = err instanceof ApiError ? where?.box?.(err) : null;
        if (box && where?.form) refuse(where.form, box, errorText(err, UNREACHED));
        else {
          // the server said no: reading the list again changes nothing, so no Try again
          setPlace({ at: where?.at ?? null, retry: false });
          setError(errorText(err, UNREACHED));
        }
      }
    } finally {
      if (here()) setDoing("");
      settle();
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
    // numbered, so that the same sentence said again is a new line and is read out again
    setProblem({ field, text, time: ++refusals.current });
    focusOn(form.elements.namedItem(field) as HTMLInputElement | null);
  }

  function makeKey(event: FormEvent<HTMLFormElement>) {
    const form = event.currentTarget;
    const [label] = fields(event, "label");
    const filled = new FormData(form);
    const role = String(filled.get("role") ?? "viewer");
    if (!label) return refuse(form, "label", "Say who the key is for.");
    // left in part, the box reads as empty and the key would be made with no end
    if ((form.elements.namedItem("stops_on") as HTMLInputElement).validity.badInput) return refuse(form, "stops_on", UNFINISHED_TIME);
    const stopsOn = String(filled.get("stops_on") ?? "");
    const reportsFrom = String(filled.get("reports_from") ?? "").trim();
    if (reportsFrom && !/^\d{4}-(0[1-9]|1[0-2])$/.test(reportsFrom)) return refuse(form, "reports_from", "Write the month as year and month, like 2026-03.");
    const limits: KeyLimits = {
      // the day ends where the person choosing it is, not in UTC
      ...(stopsOn ? { stops_on: stopsOn, time_zone: Intl.DateTimeFormat().resolvedOptions().timeZone } : {}),
      ...(reportsFrom ? { reports_from: reportsFrom } : {}),
      ...(filled.get("no_downloads") ? { downloads: false } : {}),
    };
    void change("Making the key", async (here) => {
      const empty = emptier(form);
      const before = new Set(data?.keys.map((k) => k.id));
      const answer = Object.keys(limits).length ? await api.createKey(label, role, limits) : await api.createKey(label, role);
      if (!here()) return;
      setMade({ who: answer.label, key: answer.key, portal: data?.portal_url ?? null, before, role: ROLE_NAME[role as AccessKey["role"]] });
      empty();
      announce(`Key made for ${answer.label}. Copy it now.`);
    }, "No answer came back, so the key may have been made. If it is in the list, revoke it: its value cannot be shown again.", {
      at: "keys",
      form,
      box: (refusal) => {
        if (refusal.status !== 422) return null;
        // about the tick box, so it is said beside the form and no text box is marked
        if (/downloads are off/i.test(refusal.message)) return null;
        if (/last day/i.test(refusal.message)) return "stops_on";
        return /reports from/i.test(refusal.message) ? "reports_from" : "label";
      },
    });
  }

  function connect(event: FormEvent<HTMLFormElement>) {
    const form = event.currentTarget;
    const [shop] = fields(event, "shop").map(cleanKey);
    const name = String(new FormData(form).get("name") ?? "").trim();
    if (!shop) return refuse(form, "shop", "Give the store's myshopify.com address.");
    const given = signInOf(form, NEW_STORE);
    if ("box" in given) return refuse(form, given.box, given.text);
    void change("Connecting the store", async (here) => {
      const empty = emptier(form);
      const answer = await api.connectStore(shop, given.signIn, name);
      if (!here()) return;
      empty();
      const said = [`${answer.shop} is connected.`, answer.kept].filter(Boolean).join(" ");
      setConnected(said);
      setGone("");
      // all of it: what the sign in is good for is the part a person has to act on
      announce(said);
    }, "No answer came back, so the store may be connected. Check the connections on the dashboard before trying again.", {
      at: "store",
      form,
      box: (refusal) => (refusal.status === 422 ? signInBox(refusal.message, NEW_STORE) ?? "shop" : /already connected/i.test(refusal.message) ? "shop" : null),
    });
  }

  /** Shut the two press box it was done from, and leave the person on its name. */
  function shut(within: Element) {
    const box = within.closest("details");
    if (!box) return;
    box.open = false;
    focusOn(box.querySelector("summary"));
  }

  function replaceToken(event: FormEvent<HTMLFormElement>, store: Store) {
    const form = event.currentTarget;
    event.preventDefault();
    const names = oldStore(store.id);
    const given = signInOf(form, names);
    if ("box" in given) return refuse(form, given.box, given.text);
    void change("Saving the token", async (here) => {
      const empty = emptier(form);
      const answer = await api.replaceStoreToken(store.id, given.signIn);
      if (!here()) return;
      empty();
      shut(form);
      // all of it is said: that the token was not tried, and what to press, is what a person has to act on
      const said = [`The token of ${store.shop} is replaced.`, answer.kept, "Press Sync now on the dashboard."].filter(Boolean).join(" ");
      announce(said);
      setReplaced(said);
    }, "No answer came back, so the token may have been saved. Press Sync now on the dashboard to see.", {
      at: "store",
      form,
      box: (refusal) => (refusal.status === 422 ? signInBox(refusal.message, names) : null),
    });
  }

  function disconnect(store: Store, remove = false) {
    void change(remove ? "Deleting the saved figures" : "Disconnecting the store", async (here) => {
      const answer = await (remove ? api.removeStore : api.disconnectStore)(store.id);
      if (!here()) return;
      setConnected("");
      setGone("");
      setReplaced("");
      const off = (answer.draft_lines_removed ? ` Its products were taken off your draft orders (lines: ${answer.draft_lines_removed}).` : "")
        + (answer.draft_orders_cancelled ? ` Draft orders left with nothing on them and cancelled: ${answer.draft_orders_cancelled}.` : "");
      const done = (answer.figures_kept ? `${store.shop} is disconnected. Its saved figures are kept.` : `${store.shop} is removed.`) + off;
      setGone(done);
      announce(done);
    }, "No answer came back. Check in the list whether the store is still connected.", { at: "stores" });
  }

  function addClient(event: FormEvent<HTMLFormElement>) {
    const form = event.currentTarget;
    const [name, slug, agency] = fields(event, "client", "slug", "agency");
    if (!name) return refuse(form, "client", "Type the client's name.");
    if (!slug) return refuse(form, "slug", "Give the client a short name.");
    if (!agency) return refuse(form, "agency", "Paste the agency key.");
    void change("Adding the client", async (here) => {
      const empty = emptier(form);
      const answer = await api.addClient(name, slug, agency);
      if (!here()) return;
      setClient({ who: answer.name, key: answer.key, portal: answer.portal_url });
      empty();
      announce(`${answer.name} is added. Copy its admin key now.`);
    }, "No answer came back, so the client may have been added. The same short name is then refused.", {
      at: "client",
      form,
      box: (refusal) => {
        if (/agency key/i.test(refusal.message)) return "agency";
        if (refusal.status === 409 || /short name/i.test(refusal.message)) return "slug";
        return /client's name/i.test(refusal.message) ? "client" : null;
      },
    });
  }

  function newClientKey(event: FormEvent<HTMLFormElement>) {
    const form = event.currentTarget;
    const [slug, agency] = fields(event, "lost_slug", "lost_agency");
    if (!slug) return refuse(form, "lost_slug", "Type the client's short name.");
    if (!agency) return refuse(form, "lost_agency", "Paste the agency key.");
    void change("Making the client's key", async (here) => {
      const empty = emptier(form);
      const answer = await api.newClientKey(slug, agency);
      if (!here()) return;
      setClient({ who: answer.name, key: answer.key, portal: answer.portal_url, again: true });
      empty();
      announce(`A new admin key for ${answer.name} is made. Copy it now.`);
    }, "No answer came back, so a key may have been made. Making another one does no harm.", { at: "client", form, box: (refusal) => (/agency key/i.test(refusal.message) ? "lost_agency" : /short name/i.test(refusal.message) ? "lost_slug" : null) });
  }

  const said = (at: Part | null) =>
    error && place.at === at ? (
      <div className="error" ref={at ? saidBox : undefined}>
        <span role="alert">{error}</span>
        {error === ADMIN_ONLY || !place.retry ? null : (
          <button type="button" className="linkish" onClick={() => void load(true)}>
            Try again
          </button>
        )}
      </div>
    ) : null;

  return (
    <>
      <KeyGate onSet={keyChanged} next="Make a key, connect a store or add a client." account={account} />

      {said(null)}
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
                  {k.expired && !k.revoked_at ? <span className="bad"> Expired</span> : null}
                  <div className="muted small">
                    Made {moment(k.created_at)}.{k.revoked_at ? ` Revoked ${moment(k.revoked_at)}.` : ""}
                    {k.last_used_at ? ` Last used ${moment(k.last_used_at)}.` : k.last_used_at === null ? " Not used yet." : ""}
                    {limitsOf(k)}
                  </div>
                  {!k.current && !k.revoked_at ? (
                    <details className="ask">
                      <summary aria-label={`Revoke the key of ${k.label}, made ${moment(k.created_at)}`}>Revoke</summary>
                      <p>This key stops working. This cannot be undone.</p>
                      <button
                        type="button"
                        className="linkish"
                        aria-disabled={busy || undefined}
                        onClick={() =>
                          void change("Revoking the key", async () => {
                            await api.revokeKey(k.id);
                            announce(`The key of ${k.label} is revoked.`);
                          }, "No answer came back. Check in the list whether the key is revoked.", { at: "keys" })
                        }
                        aria-label={`Yes, revoke it: ${k.label}`}
                      >
                        Yes, revoke it
                      </button>
                    </details>
                  ) : null}
                </li>
              ))}
            </ul>
            <form ref={draft("key")} className="signing-form" onSubmit={makeKey} noValidate>
              <Box name="label" text="Who the key is for" problem={problem}>
                {(marks) => <input type="text" name="label" autoComplete="off" maxLength={80} {...marks} />}
              </Box>
              <label className="field">
                Role
                <select name="role" defaultValue="viewer" data-fresh>
                  {Object.entries(ROLES).map(([value, text]) => (
                    <option key={value} value={value}>
                      {text}
                    </option>
                  ))}
                </select>
              </label>
              <Box name="stops_on" text="Last day it works (optional)" problem={problem}>
                {(marks) => <input type="date" name="stops_on" {...marks} />}
              </Box>
              <Box name="reports_from" text="Reports from month (optional)" problem={problem}>
                {(marks) => <input type="text" name="reports_from" placeholder="2026-03" inputMode="numeric" autoComplete="off" maxLength={10} {...marks} />}
              </Box>
              <label className="check">
                <input type="checkbox" name="no_downloads" /> No file downloads
              </label>
              <p className="muted small">A key with no file downloads cannot sign a document, since the signer has to be able to open it.</p>
              <button type="submit" className="primary" aria-disabled={busy || undefined}>
                Make key
              </button>
            </form>
            {doing === "Making the key" || doing === "Revoking the key" ? <Waiting what={doing} /> : null}
            {said("keys")}
            {made && !data.keys.some((k) => k.revoked_at && k.label === made.who && !made.before?.has(k.id)) ? (
              <div ref={madeBox} className="ok-note">
                <span>Key for {made.who}.{made.role ? ` Its role is ${made.role}.` : ""} Copy it now, it is shown once.</span>
                <Copyable text={made.key} label="Copy the new key" />
              </div>
            ) : null}
          </section>

          <section data-focus-home aria-labelledby="store-heading">
            <h2 id="store-heading">Connect a store</h2>
            {data.stores && data.stores.length > 0 ? (
              <ul className="signing-list" aria-label="Connected stores">
                {data.stores.map((s) => (
                  <li key={s.id}>
                    <strong>{s.name ?? s.shop}</strong>
                    {s.name ? ` (${s.shop})` : ""}
                    {s.sign_in ? <div className="muted small">Signs in with: {s.sign_in}</div> : null}
                    {data.can_connect_store ? (
                      <details className="ask">
                        <summary aria-label={`Replace token of ${s.shop}`}>Replace token</summary>
                        <form ref={draft(`token-${s.id}`)} className="signing-form" aria-label={`New token of ${s.shop}`} onSubmit={(e) => replaceToken(e, s)} noValidate>
                          <SignInBoxes names={oldStore(s.id)} token="New access token" problem={problem} />
                          <button type="submit" className="primary" aria-label={`Save token: ${s.shop}`} aria-disabled={busy || undefined}>
                            Save token
                          </button>
                        </form>
                      </details>
                    ) : null}
                    <details className="ask">
                      <summary aria-label={`Disconnect ${s.shop}`}>Disconnect</summary>
                      <p>Syncing stops and the token is removed. Figures already saved are kept.</p>
                      <p>Its products are taken off your draft purchase orders. A draft with nothing left on it is cancelled and cannot be reopened.</p>
                      <OpenDisputes dates={waiting.filter((d) => d.connection_id === s.id).map((d) => d.evidence_due_by)} />
                      <button type="button" className="linkish" aria-disabled={busy || undefined} aria-label={`Yes, disconnect it: ${s.shop}`} onClick={() => disconnect(s)}>
                        Yes, disconnect it
                      </button>
                      <p>Connected by mistake? Its figures can be deleted too. They leave the dashboard and the exports and cannot be brought back.</p>
                      <button type="button" className="linkish" aria-disabled={busy || undefined} aria-label={`Disconnect and delete its figures: ${s.shop}`} onClick={() => disconnect(s, true)}>
                        Disconnect and delete its figures
                      </button>
                    </details>
                  </li>
                ))}
              </ul>
            ) : null}
            {data.disconnected && data.disconnected.length > 0 ? (
              <>
                <h3 className="sub-heading">Disconnected, with figures kept</h3>
                <ul className="signing-list" aria-label="Disconnected, with figures kept">
                  {data.disconnected.map((s) => (
                    <li key={s.id}>
                      <strong>{s.name ?? s.account}</strong>
                      {s.name ? ` (${s.account})` : ""}
                      <details className="ask">
                        <summary aria-label={`Delete its figures: ${s.account}`}>Delete its figures</summary>
                        <p>They leave the dashboard and the exports and cannot be brought back.</p>
                        <button type="button" className="linkish" aria-disabled={busy || undefined} aria-label={`Yes, delete them: the figures of ${s.account}`} onClick={() => disconnect({ id: s.id, shop: s.account, name: s.name }, true)}>
                          Yes, delete them
                        </button>
                      </details>
                    </li>
                  ))}
                </ul>
              </>
            ) : null}
            {doing === "Saving the token" || doing === "Disconnecting the store" || doing === "Deleting the saved figures" ? <Waiting what={doing} /> : null}
            {replaced ? <p className="ok-note">{replaced}</p> : null}
            {/* under the list the row left, where the screen still is: on a phone the foot of the form is a screen away */}
            {gone ? (
              <p className="ok-note" data-focus-target>
                {gone}
              </p>
            ) : null}
            {said("stores")}
            {data.can_connect_store ? (
              <>
                <form ref={draft("store")} className="signing-form" onSubmit={connect} noValidate>
                  <Box name="shop" text="Store address" problem={problem}>
                    {(marks) => <input type="text" name="shop" autoComplete="off" placeholder="example.myshopify.com" maxLength={200} {...marks} />}
                  </Box>
                  <SignInBoxes names={NEW_STORE} token="Access token" problem={problem} />
                  <label className="field">
                    Name (optional)
                    <input type="text" name="name" autoComplete="off" maxLength={120} />
                  </label>
                  <button type="submit" className="primary" aria-disabled={busy || undefined}>
                    Connect store
                  </button>
                </form>
                {doing === "Connecting the store" ? <Waiting what={doing} /> : null}
                {said("store")}
                <p className="muted small">After connecting, press Sync now on the dashboard.</p>
                {connected ? <p className="ok-note">{connected}</p> : null}
              </>
            ) : (
              // COPY-OK: the setting's own name, for whoever runs the server
              <p className="muted">This server cannot keep store tokens. Its owner sets CREDENTIAL_KEYS.</p>
            )}
          </section>

          {data.connections ? <PlatformSection key={apiKey} connections={data.connections} canKeep={data.can_connect_store} onChanged={readAgain} /> : null}

          <section data-focus-home aria-labelledby="client-heading">
            <h2 id="client-heading">Add a client</h2>
            {data.can_add_client ? (
              <>
                <form ref={draft("client")} className="signing-form" onSubmit={addClient} noValidate>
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
                {doing === "Adding the client" ? <Waiting what={doing} /> : null}
                {said("client")}
                {client ? (
                  <div ref={clientBox} className="ok-note">
                    <span>{client.again ? `A new admin key for ${client.who}${stopAfter(client.who)}` : `${client.who} is added.`} Copy its admin key now, it is shown once.</span>
                    <Copyable text={client.key} label="Copy the client's admin key" />
                    {client.portal ? <Copyable text={client.portal} label="Copy the client's portal address" /> : null}
                  </div>
                ) : null}
                <details className="ask">
                  <summary>A client&apos;s admin key is lost</summary>
                  <form ref={draft("lost-key")} className="signing-form" aria-label="Make a new admin key for a client" onSubmit={newClientKey} noValidate>
                    <Box name="lost_slug" text="Short name" problem={problem}>
                      {(marks) => <input type="text" name="lost_slug" autoComplete="off" maxLength={63} {...marks} />}
                    </Box>
                    <Box name="lost_agency" text="Agency key" problem={problem}>
                      {(marks) => <input type="password" name="lost_agency" autoComplete="off" maxLength={200} {...marks} />}
                    </Box>
                    <button type="submit" className="primary" aria-disabled={busy || undefined}>
                      Make a new admin key
                    </button>
                  </form>
                </details>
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
