"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { Answer, answerId, type Answered } from "@/components/Answer";
import { KeyGate } from "@/components/KeyGate";
import { Waiting } from "@/components/Waiting";
import { useAccount, type Account } from "@/lib/account";
import { announce } from "@/lib/announce";
import { focusOn } from "@/lib/focus";
import { ApiError, api, errorText, unanswered, type Social } from "@/lib/api";
import { clearMarks, markBox } from "@/lib/boxes";
import { UNFINISHED_TIME, utcStamp } from "@/lib/messages";

const UNREACHED = "Could not reach the server. Check your connection, then try again.";
const NAMES: Record<string, string> = { bluesky: "Bluesky", pinterest: "Pinterest" };

async function checkKey(): Promise<Account> {
  try {
    const me = await api.me();
    return { state: "ok", role: me.role, name: me.account, slug: me.slug };
  } catch (err) {
    return err instanceof ApiError && (err.status === 401 || err.status === 403) ? { state: "refused" } : { state: "unchecked" };
  }
}

const read = (form: HTMLFormElement, name: string) => String(new FormData(form).get(name) ?? "").trim();

/** The box a refusal is about, from the server's field names, or from its words where it answers with a sentence. */
const BOXES: Record<string, string> = { text: "text", title: "title", image_url: "image", link: "link", publish_at: "at", account_id: "account" };
const NAMED: [RegExp, string][] = [[/already passed/i, "at"], [/image/i, "image"], [/title/i, "title"], [/characters|write (the|a|some) /i, "text"]];

function markRefused(form: HTMLFormElement, err: unknown, at: string) {
  if (!(err instanceof ApiError)) return;
  const named = err.fields.map((field) => BOXES[field] ?? `field-${field}`);
  const inWords = NAMED.filter(([words]) => words.test(err.message)).map(([, box]) => box);
  for (const name of [...named, ...inWords]) if (markBox(form, name, answerId(at))) return;
  // a network that refused the details: the password box is the one to type again
  const secret = form.querySelector<HTMLInputElement>('input[type="password"]');
  if (at === "connect" && err.status === 422 && secret) markBox(form, secret.name, answerId(at));
}

export function PublishPanel() {
  const [apiKey, setApiKey] = useState(null as string | null);
  const [data, setData] = useState(null as Social | null);
  // what became of the last press, shown beside what was pressed
  const [answer, setAnswer] = useState(null as Answered);
  // a read that failed is kept apart from a refused action: the next read that works clears it
  const [unread, setUnread] = useState(null as string | null);
  const [network, setNetwork] = useState("bluesky");
  const [unfinished, setUnfinished] = useState(false);
  const account = useAccount(apiKey, checkKey, data);
  const latest = useRef(0);
  const busy = useRef(false);
  const admin = account.state === "ok" && account.role === "admin";
  const maySend = !(account.state === "ok" && account.role === "viewer");

  const load = useCallback(async () => {
    const mine = ++latest.current;
    if (!window.localStorage.getItem("apiKey")) return setData(null);
    try {
      const answer = await api.social();
      if (mine !== latest.current) return;
      setData(answer);
      setUnread(null);
    } catch (err) {
      if (mine !== latest.current) return;
      if (err instanceof ApiError && (err.status === 401 || err.status === 403)) setData(null);
      setUnread(errorText(err, UNREACHED));
    }
  }, []);

  const keyChanged = useCallback(
    (key: string | null) => {
      setApiKey(key);
      setData(null);
      setAnswer(null);
      setUnread(null);
      void load();
    },
    [load],
  );
  useEffect(() => keyChanged(window.localStorage.getItem("apiKey")), [keyChanged]);
  const waitingOnOne = data?.posts.some((p) => p.state === "sending" || (p.state === "queued" && new Date(p.publish_at).getTime() <= Date.now() + 60_000)) ?? false;
  useEffect(() => {
    if (!waitingOnOne) return;
    const timer = setInterval(() => void load(), 3000);
    return () => clearInterval(timer);
  }, [waitingOnOne, load]);

  /** One change at a time. `at` is where its answer is said. */
  async function change(event: FormEvent<HTMLFormElement>, at: string, what: string, run: (form: HTMLFormElement) => Promise<string>) {
    event.preventDefault();
    const form = event.currentTarget;
    if (busy.current) return;
    busy.current = true;
    clearMarks(form);
    setAnswer({ at, doing: what });
    try {
      const said = await run(form);
      form.reset();
      setAnswer({ at, done: said });
      announce(said);
    } catch (err) {
      setAnswer({ at, error: unanswered(err) ? "No answer came back. Look at the lists on this page before trying again." : errorText(err, UNREACHED) });
      markRefused(form, err, at);
    } finally {
      await load();
      busy.current = false;
    }
  }

  return (
    <>
      <KeyGate onSet={keyChanged} next="Connect an account, then write a post." account={account} readOnly="A viewer key can read this page. Posting needs an operator or admin key." />
      {unread ? (
        <div className="error">
          <span role="alert">{unread}</span>
          {data ? null : (
            <button
              type="button"
              className="linkish"
              onClick={() => {
                setUnread(null);
                void load();
              }}
            >
              Try again
            </button>
          )}
        </div>
      ) : null}
      {apiKey && !data && !unread ? <Waiting what="Loading" /> : null}

      {data ? (
        <>
          {maySend ? (
          <section aria-labelledby="write-heading">
            <h2 id="write-heading">Write a post</h2>
            {data.accounts.length === 0 ? <p className="muted">Connect an account below to write a post.</p> : null}
            {data.accounts.length > 0 ? (
              <form
                className="signing-form"
                aria-label="Write a post"
                onSubmit={(e) => {
                  // left in part, the box reads as empty and the post would go out at once
                  const when = e.currentTarget.elements.namedItem("at") as HTMLInputElement;
                  setUnfinished(when.validity.badInput);
                  if (when.validity.badInput) {
                    e.preventDefault();
                    focusOn(when);
                    return;
                  }
                  void change(e, "write", "Queueing the post", async (form) => {
                    const at = read(form, "at");
                    await api.queuePost({
                      account_id: read(form, "account"),
                      text: read(form, "text"),
                      title: read(form, "title"),
                      image_url: read(form, "image"),
                      link: read(form, "link"),
                      // the box gives the time on this computer's clock
                      ...(at ? { publish_at: new Date(at).toISOString() } : {}),
                    });
                    return at ? "The post is scheduled." : "The post is on its way.";
                  });
                }}
                noValidate
              >
                <label className="field">
                  Account
                  <select name="account">
                    {data.accounts.map((a) => (
                      <option key={a.id} value={a.id}>
                        {NAMES[a.network] ?? a.network}: {a.account}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="field">
                  Text
                  <textarea name="text" rows={3} maxLength={800} />
                </label>
                <label className="field">
                  Title (Pinterest) or image description
                  <input type="text" name="title" autoComplete="off" maxLength={100} />
                </label>
                <label className="field">
                  Image address
                  <input type="url" name="image" autoComplete="off" placeholder="https://" maxLength={2000} />
                </label>
                <label className="field">
                  Link
                  <input type="url" name="link" autoComplete="off" placeholder="https://" maxLength={2000} />
                </label>
                <label className="field">
                  When (leave empty for now)
                  <input type="datetime-local" name="at" {...(unfinished ? { "aria-invalid": true, "aria-describedby": "publish-when-problem" } : {})} />
                </label>
                {unfinished ? (
                  <p id="publish-when-problem" className="bad small" role="alert">
                    {UNFINISHED_TIME}
                  </p>
                ) : null}
                <button type="submit" className="primary">
                  Post
                </button>
              </form>
            ) : null}
            <Answer answer={answer} at="write" />
          </section>
          ) : null}

          <section aria-labelledby="posts-heading">
            <h2 id="posts-heading">Posts</h2>
            {data.posts.length === 0 ? <p className="empty">Nothing has been posted yet.</p> : null}
            <ul className="signing-list" aria-label="Posts">
              {data.posts.map((p) => (
                <li key={p.id}>
                  <strong>{NAMES[p.network] ?? p.network}</strong> {p.state}
                  {p.detail ? ` (${p.detail})` : ""}
                  <div>{p.text || p.title}</div>
                  <div className="muted small">
                    {p.account}, {utcStamp(p.publish_at)}
                  </div>
                  {p.url ? (
                    <a href={p.url} target="_blank" rel="noreferrer" aria-label={`View post: ${p.text || p.title}`}>
                      View post
                    </a>
                  ) : null}
                  {p.state === "queued" && maySend ? (
                    <form onSubmit={(e) => change(e, "posts", "Cancelling", async () => (await api.cancelPost(p.id), "The post is cancelled."))}>
                      <button type="submit" className="linkish">
                        Cancel
                      </button>
                    </form>
                  ) : null}
                </li>
              ))}
            </ul>
            <Answer answer={answer} at="posts" />
          </section>

          <section aria-labelledby="accounts-heading">
            <h2 id="accounts-heading">Accounts</h2>
            {data.accounts.length === 0 ? <p className="muted">No account is connected yet.</p> : null}
            <ul className="signing-list" aria-label="Accounts">
              {data.accounts.map((a) => (
                <li key={a.id}>
                  <strong>{NAMES[a.network] ?? a.network}</strong> {a.account}
                  {admin ? (
                    <details className="ask">
                      <summary aria-label={`Disconnect ${a.account}`}>Disconnect</summary>
                      <form onSubmit={(e) => change(e, "accounts", "Disconnecting", async () => (await api.removeSocial(a.id), `${a.account} is disconnected.`))}>
                        <p className="muted small">Its waiting posts are cancelled.</p>
                        <button type="submit" className="primary">
                          Disconnect it
                        </button>
                      </form>
                    </details>
                  ) : null}
                </li>
              ))}
            </ul>
            <Answer answer={answer} at="accounts" />
            {!data.can_connect ? <p className="muted">This server cannot keep account passwords yet.</p> : null}
            {admin && data.can_connect ? (
              <form
                className="signing-form"
                aria-label="Connect an account"
                onSubmit={(e) =>
                  change(e, "connect", "Checking the account", async (form) => {
                    const fields = Object.fromEntries((data.networks[network] ?? []).map((f) => [f.key, read(form, `field-${f.key}`)]));
                    const answer = await api.connectSocial({ network, fields });
                    return `${answer.account} is connected.`;
                  })
                }
                noValidate
              >
                <label className="field">
                  Network
                  <select name="network" value={network} onChange={(e) => setNetwork(e.target.value)}>
                    {Object.keys(data.networks).map((name) => (
                      <option key={name} value={name}>
                        {NAMES[name] ?? name}
                      </option>
                    ))}
                  </select>
                </label>
                {(data.networks[network] ?? []).map((f) => (
                  <label className="field" key={`${network}-${f.key}`}>
                    {f.label}
                    <input type={f.secret ? "password" : "text"} name={`field-${f.key}`} autoComplete="off" maxLength={1000} />
                  </label>
                ))}
                <button type="submit" className="primary">
                  Connect
                </button>
              </form>
            ) : null}
            <Answer answer={answer} at="connect" />
          </section>
        </>
      ) : null}
    </>
  );
}
