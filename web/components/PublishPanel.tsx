"use client";

import { useCallback, useEffect, useId, useRef, useState, type FormEvent } from "react";
import { Answer, answerId, withGap } from "@/components/Answer";
import { KeptSelect } from "@/components/KeptSelect";
import { KeyGate } from "@/components/KeyGate";
import { TryAgain } from "@/components/TryAgain";
import { Waiting } from "@/components/Waiting";
import { useAccount, type Account } from "@/lib/account";
import { useFailure } from "@/lib/failure";
import { focusOn, moved, showOlder, shut } from "@/lib/focus";
import { announce } from "@/lib/announce";
import { ApiError, api, errorText, type NewPost, type Social, type SocialPost } from "@/lib/api";
import { emptier, markBox, takeNewer } from "@/lib/boxes";
import { shortWords, UNFINISHED_TIME } from "@/lib/messages";
import { usePress, type Place } from "@/lib/press";
import { newKey } from "@/lib/send-key";
import { draft, editDraft, useKept } from "@/lib/drafts";
import { useLateWrites } from "@/lib/late";

const UNREACHED = "Could not reach the server. Check your connection, then try again.";
const NAMES: Record<string, string> = { bluesky: "Bluesky", pinterest: "Pinterest" };
/** How many more earlier posts one press asks for; the server's first answer holds as many. */
const MORE = 50;
/** What a post that did not go out, or may not have, offers to do with its words. */
const AGAIN: Record<string, string> = { failed: "Correct and post again", cancelled: "Post again", unknown: "Post again if it is missing" };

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
/** Tried in this order: "Write something or give an image" is about the text. */
const NAMED: [RegExp, string][] = [
  [/the link is/i, "link"],
  [/already passed|within a year/i, "at"], [/write something|characters|write (the|a|some) /i, "text"], [/image/i, "image"], [/title/i, "title"],
  [/connect that account|not connected/i, "account"],
];

function markRefused(form: HTMLFormElement, err: unknown, at: string) {
  if (!(err instanceof ApiError)) return;
  const named = err.fields.map((field) => BOXES[field] ?? `field-${field}`);
  const inWords = NAMED.filter(([words]) => words.test(err.message)).map(([, box]) => box);
  for (const name of [...named, ...inWords]) if (markBox(form, name, answerId(at))) return;
  if (at !== "connect" || err.status !== 422) return;
  // a box left empty is the one to fill; with all of them filled, the network refused the details and the password box is the one to type again
  const empty = [...form.querySelectorAll<HTMLInputElement>('input[name^="field-"]')].find((box) => !box.value.trim());
  const marked = empty ?? form.querySelector<HTMLInputElement>('input[type="password"]');
  if (marked) markBox(form, marked.name, answerId(at));
}

/** A stored time as the date and time box takes it: this computer's clock, to the minute. */
function localTime(iso: string): string {
  const at = new Date(iso);
  return new Date(at.getTime() - at.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
}

/** A post's time on this computer's clock, with the zone, so that it reads the same as the box that sets it. */
function hereStamp(iso: string): string {
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return iso;
  const zone = new Intl.DateTimeFormat("en-US", { timeZoneName: "short" }).formatToParts(at).find((part) => part.type === "timeZoneName")?.value;
  return `${localTime(iso).replace("T", " ")} ${zone}`;
}

type Accounts = Social["accounts"];
type Start = Partial<NewPost>;

const BLUESKY_LIMIT = 300;
const characters = new Intl.Segmenter();

/** How long the post in these boxes is as Bluesky counts it, the link included. Nothing for an empty box or another network. */
function lengthOf(form: HTMLFormElement, accounts: Accounts): { words: string; over: boolean } {
  if (accounts.find((a) => a.id === read(form, "account"))?.network !== "bluesky") return { words: "", over: false };
  const [text, link] = [read(form, "text"), read(form, "link")];
  const whole = link && !text.includes(link) ? `${text} ${link}` : text;
  const length = [...characters.segment(whole)].length;
  const over = length > BLUESKY_LIMIT;
  return { words: length ? `${length} of ${BLUESKY_LIMIT} characters for Bluesky${over ? `, ${length - BLUESKY_LIMIT} over` : ""}` : "", over };
}

/** What the boxes of a post form hold. A time left as it was is sent back exactly, so that saving does not move it by its seconds. */
function postFrom(form: HTMLFormElement, start: Start): NewPost {
  const at = read(form, "at");
  // the box gives the time on this computer's clock
  const when = !at ? undefined : start.publish_at && at === localTime(start.publish_at) ? start.publish_at : new Date(at).toISOString();
  return {
    account_id: read(form, "account"),
    text: read(form, "text"),
    title: read(form, "title"),
    image_url: read(form, "image"),
    link: read(form, "link"),
    ...(when ? { publish_at: when } : {}),
  };
}

function PostForm({ label, button, accounts, start = {}, send, kept, edits }: { label: string; button: string; accounts: Accounts; start?: Start; send: (event: FormEvent<HTMLFormElement>) => void; kept?: string; edits?: string }) {
  const [unfinished, setUnfinished] = useState(false);
  const problem = useId();
  // the post's own account is no longer connected: nothing is picked for them, or a Pin would go out on another network
  const lost = start.account_id !== undefined && !accounts.some((a) => a.id === start.account_id);
  const [unpicked, setUnpicked] = useState(false);
  const which = useId();
  const counter = useId();
  const boxes = useRef(null as HTMLFormElement | null);
  const [length, setLength] = useState({ words: "", over: false });
  const count = () => {
    if (!boxes.current) return;
    const next = lengthOf(boxes.current, accounts);
    setLength((was) => (was.words === next.words ? was : next));
  };
  // after every drawing too: boxes are filled from a kept draft and emptied after a post without anything being typed
  useEffect(count);
  const ref = useCallback(
    (form: HTMLFormElement | null) => {
      boxes.current = form;
      // a new post keeps its words; an edit and a post made again keep what was changed in the words of the post
      return kept ? draft(kept)(form) : edits ? editDraft(edits)(form) : undefined;
    },
    [kept, edits],
  );
  return (
    <form
      ref={ref}
      onInput={count}
      onChange={count}
      className="signing-form"
      aria-label={label}
      onSubmit={(e) => {
        // left in part, the box reads as empty and the post would go out at once
        const when = e.currentTarget.elements.namedItem("at") as HTMLInputElement;
        setUnfinished(when.validity.badInput);
        if (when.validity.badInput) {
          e.preventDefault();
          focusOn(when);
          return;
        }
        const account = e.currentTarget.elements.namedItem("account") as HTMLSelectElement;
        const none = !accounts.some((a) => a.id === account.value);
        setUnpicked(none);
        if (none) {
          e.preventDefault();
          focusOn(account);
          return;
        }
        send(e);
      }}
      noValidate
    >
      <label className="field">
        Account
        <KeptSelect
          name="account"
          gone="not connected"
          choices={[...(lost ? [{ value: "", label: "Choose an account" }] : []), ...accounts.map((a) => ({ value: a.id, label: `${NAMES[a.network] ?? a.network}: ${a.account}` }))]}
          defaultValue={lost ? "" : (start.account_id ?? accounts[0]?.id)}
          onChange={() => setUnpicked(false)}
          {...(lost || unpicked ? { "aria-describedby": which } : {})}
          {...(unpicked ? { "aria-invalid": true } : {})}
        />
      </label>
      {lost ? (
        <p id={which} className={unpicked ? "bad small" : "muted small"} role={unpicked ? "alert" : undefined}>
          The account this post was for is not connected. Connect it again, or choose another one before posting.
        </p>
      ) : unpicked ? (
        <p id={which} className="bad small" role="alert">
          Choose a connected account before posting.
        </p>
      ) : null}
      <div className="field counted">
        <label className="field">
          Text
          <textarea name="text" rows={3} maxLength={800} defaultValue={start.text} aria-describedby={length.words ? counter : undefined} />
        </label>
        {/* the line is there before anything is typed, so the count does not push the other boxes along when it appears */}
        <p id={counter} className={length.over ? "bad small" : "muted small"}>
          {length.words || "\u00a0"}
        </p>
      </div>
      <label className="field">
        Title (Pinterest) or image description
        <input type="text" name="title" autoComplete="off" maxLength={100} defaultValue={start.title} />
      </label>
      <label className="field">
        Image address, up to 1 MB for Bluesky
        <input type="url" name="image" autoComplete="off" placeholder="https://" maxLength={2000} defaultValue={start.image_url} />
      </label>
      <label className="field">
        Link
        <input type="url" name="link" autoComplete="off" placeholder="https://" maxLength={2000} defaultValue={start.link} />
      </label>
      <label className="field">
        When (leave empty for now)
        <input type="datetime-local" name="at" defaultValue={start.publish_at ? localTime(start.publish_at) : ""} {...(unfinished ? { "aria-invalid": true, "aria-describedby": problem } : {})} />
      </label>
      {unfinished ? (
        <p id={problem} className="bad small" role="alert">
          {UNFINISHED_TIME}
        </p>
      ) : null}
      <button type="submit" className="primary">
        {button}
      </button>
    </form>
  );
}

const boxesOf = (p: SocialPost): NewPost => ({ account_id: p.account_id, text: p.text, title: p.title, image_url: p.image_url, link: p.link, publish_at: p.publish_at });
const shown = (post: NewPost) => ({ account: post.account_id, text: post.text, title: post.title, image: post.image_url, link: post.link, at: post.publish_at ? localTime(post.publish_at) : "" });

type Run = (form: HTMLFormElement) => Promise<string>;

/**
 * The boxes of a waiting post. What they were drawn from goes with the save, so that one made from an old screen is refused; the boxes then
 * take what someone else changed and keep what was typed.
 */
function EditPost({ post, label, accounts, save, lost }: { post: SocialPost; label: string; accounts: Accounts; save: (event: FormEvent<HTMLFormElement>, run: Run) => void; lost: (words: string) => void }) {
  const [drawn, setDrawn] = useState(() => boxesOf(post));
  return (
    <PostForm
      label={label}
      button="Save post"
      accounts={accounts}
      start={drawn}
      send={(e) =>
        save(e, async (form) => {
          const sent = postFrom(form, drawn);
          try {
            await api.changePost(post.id, { ...sent, seen: drawn });
          } catch (err) {
            const now = err instanceof ApiError && err.status === 409 ? (await api.social()).posts.find((p) => p.id === post.id) : undefined;
            if (now) {
              // its row moves and these boxes go with it
              if (now.state !== "queued" && sent.text !== drawn.text) lost(sent.text ?? "");
              takeNewer(form, shown(drawn), shown(boxesOf(now)));
              setDrawn(boxesOf(now));
            }
            throw err;
          }
          setDrawn(sent);
          return "The post is saved.";
        })
      }
    />
  );
}

function Address({ label, url }: { label: string; url: string }) {
  return (
    <div className="small">
      {label}:{" "}
      {/^https?:\/\//i.test(url) ? (
        <a href={url} target="_blank" rel="noreferrer">
          {url}
        </a>
      ) : (
        url
      )}
    </div>
  );
}

export function PublishPanel() {
  const [apiKey, setApiKey] = useState(null as string | null);
  const [data, setData] = useState(null as Social | null);
  // a read that failed is kept apart from a refused action: the next read that works clears it
  const [unread, setUnread] = useFailure();
  const [network, setNetwork] = useKept("social-network", "bluesky");
  const account = useAccount(apiKey, checkKey, data);
  const latest = useRef(0);
  // how many earlier posts to ask for, once more than the first answer holds were asked for
  const past = useRef(0);
  // what each post was at the last read, to say what became of the ones that were waiting
  const states = useRef(new Map<string, string>());
  const admin = account.state === "ok" && account.role === "admin";
  const maySend = !(account.state === "ok" && account.role === "viewer");

  // true once the posts are on the screen, where a press can be answered beside what was pressed
  const drawn = useRef(false);
  /** `again` is a press: a failure that reads as the one on screen is then said. A poll is not one. `beside` takes the failure of a press made on the lists. */
  // what was typed into the boxes of a post that went before it was saved
  const [unsaved, setUnsaved] = useState("");
  const load = useCallback(async (again?: boolean, beside?: (words: string) => void) => {
    const mine = ++latest.current;
    if (!window.localStorage.getItem("apiKey")) return setData(null);
    try {
      const answer = await (past.current ? api.social(past.current) : api.social());
      if (mine !== latest.current) return;
      const ended = answer.posts.filter((p) => ["queued", "sending"].includes(states.current.get(p.id) ?? "") && (p.state === "published" || p.state === "failed"));
      // words typed into the edit boxes of a post that has stopped waiting are handed back before the boxes go
      for (const p of answer.posts.filter((p) => states.current.get(p.id) === "queued" && p.state !== "queued")) {
        const box = document.querySelector<HTMLTextAreaElement>(`[data-post="${p.id}"] textarea[name="text"]`);
        if (box && box.value !== box.defaultValue) setUnsaved(box.value);
      }
      states.current = new Map(answer.posts.map((p) => [p.id, p.state]));
      if (ended.length > 0)
        announce(ended.map((p) => `The post "${shortWords(p.text || p.title, "with no text")}" ${p.state === "published" ? "is published" : `failed${p.detail ? `: ${p.detail.replace(/[.]+$/, "")}` : ""}`}.`).join(" "));
      setData(answer);
      drawn.current = true;
      setUnread(null);
    } catch (err) {
      if (mine !== latest.current) return;
      if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
        drawn.current = false;
        setData(null);
      }
      // the top of the page can be screens above what was pressed
      if (beside && drawn.current) return void beside(errorText(err, UNREACHED));
      setUnread(errorText(err, UNREACHED), again);
    }
  }, [setUnread]);
  useLateWrites(load);

  // what became of the last press, shown beside what was pressed
  const { answer, setAnswer, press } = usePress(load, apiKey);

  const keyChanged = useCallback(
    (key: string | null) => {
      setApiKey(key);
      drawn.current = false;
      setData(null);
      setAnswer(null);
      setUnread(null);
      past.current = 0;
      states.current = new Map();
      setUnsaved("");
      void load();
    },
    [load, setAnswer],
  );
  useEffect(() => keyChanged(window.localStorage.getItem("apiKey")), [keyChanged]);
  const waitingOnOne = data?.posts.some((p) => p.state === "sending" || (p.state === "queued" && new Date(p.publish_at).getTime() <= Date.now() + 60_000)) ?? false;
  useEffect(() => {
    if (!waitingOnOne) return;
    const timer = setInterval(() => void load(), 3000);
    return () => clearInterval(timer);
  }, [waitingOnOne, load]);
  // a post further ahead starts that watching as its time comes near: nothing else draws the page again until then
  const [, wake] = useState(0);
  const soonest = Math.min(...(data?.posts.filter((p) => p.state === "queued").map((p) => new Date(p.publish_at).getTime()) ?? []));
  useEffect(() => {
    if (waitingOnOne || !Number.isFinite(soonest)) return;
    const timer = setTimeout(() => wake((n) => n + 1), Math.min(Math.max(soonest - 60_000 - Date.now(), 1000), 3_600_000));
    return () => clearTimeout(timer);
  });

  /** One change at a time. `at` is where its answer is said. The boxes are emptied once it worked, unless they hold what is now stored (`keep`). */
  function change(event: FormEvent<HTMLFormElement>, at: string, what: string, run: (form: HTMLFormElement) => Promise<string>, place?: Place, keep = false) {
    event.preventDefault();
    const form = event.currentTarget;
    // an opened box inside a row is shut once it has done its work
    const opened = place ? form.closest("details") : null;
    void press(
      at,
      form,
      what,
      async () => {
        const empty = emptier(form);
        const said = await run(form);
        if (!keep) empty();
        if (opened) shut(opened);
        return said;
      },
      (err) => markRefused(form, err, at),
      place,
    );
  }

  const usable = data?.accounts.filter((a) => a.connected !== false) ?? [];
  // the first account brings the form for a post in above the one just used: what was being used is brought back into view
  const had = useRef<number | null>(null);
  const count = data ? usable.length : null;
  useEffect(() => {
    if (had.current === 0 && count) requestAnimationFrame(() => (moved() ? undefined : (document.activeElement as HTMLElement | null)?.scrollIntoView?.({ block: "center" })));
    had.current = count;
  }, [count]);
  const named = (id: string) => {
    const found = usable.find((a) => a.id === id);
    return found ? `${NAMES[found.network] ?? found.network}: ${found.account}` : "the account";
  };

  // the key of the post still waiting for an answer, and the post it was made for
  const pending = useRef({ text: "", key: "" });

  /** Queue what a form holds, and say where it went. */
  async function queue(form: HTMLFormElement, replaces?: string) {
    const post = { ...postFrom(form, {}), ...(replaces ? { replaces } : {}) };
    const to = named(post.account_id);
    const text = JSON.stringify(post);
    if (pending.current.text !== text) pending.current = { text, key: newKey() };
    const answer = await api.queuePost({ ...post, key: pending.current.key });
    pending.current = { text: "", key: "" };
    // the words stay in the boxes; the next press is a post of its own, made by someone who has looked
    if (answer.already && answer.state === "unknown") {
      throw new ApiError(409, `That post may already be on ${to}, so it was not sent again. Look there, and press Post again only if it is missing.`);
    }
    if (answer.already && (answer.state === "failed" || answer.state === "cancelled")) {
      throw new ApiError(409, "That post was already posted again, and that try did not go out. Use the newer entry under Earlier posts.");
    }
    if (answer.already && answer.state === "published") return `That post is already on ${to}, so it was not sent twice.`;
    if (answer.already) return `That post was already queued for ${to}, so it was not queued twice.`;
    return post.publish_at ? `The post is scheduled for ${to}.` : `The post is on its way to ${to}.`;
  }

  function row(p: SocialPost, list: string, index: number) {
    const at = `post:${p.id}`;
    const place = { list, place: index };
    // the account is part of the name: the same words are often queued for two accounts at the same minute
    const what = `${shortWords(p.text || p.title, "the post with no text")}, ${NAMES[p.network] ?? p.network}: ${p.account}, ${hereStamp(p.publish_at)}`;
    const unusable = p.state === "queued" && !usable.some((one) => { return one.id === p.account_id; });
    const ended = p.state === "queued" && !unusable && !!usable.find((one) => one.id === p.account_id)?.problem;
    const again = AGAIN[p.state];
    return (
      <li key={p.id}>
        <strong>{NAMES[p.network] ?? p.network}</strong> {p.state}
        {p.detail ? ` (${p.detail})` : ""}
        <div>{p.text}</div>
        {p.title ? (
          <div className="small">
            {p.network === "pinterest" ? "Title" : "Image description"}: {p.title}
          </div>
        ) : null}
        {p.image_url ? <Address label="Image" url={p.image_url} /> : null}
        {p.link ? <Address label="Link" url={p.link} /> : null}
        <div className="muted small">
          {p.account}, {hereStamp(p.publish_at)}
        </div>
        {unusable ? <div className="bad small">This account is not connected, so this post will fail. {admin ? "Connect it again below." : "An admin key connects it again."}</div> : null}
        {ended ? <div className="bad small">This account&apos;s sign-in has ended, so this post will fail. {admin ? "Connect it again below." : "An admin key connects it again."}</div> : null}
        {p.url ? (
          <a href={p.url} target="_blank" rel="noreferrer" aria-label={`View post: ${what}`}>
            View post
          </a>
        ) : null}
        {p.state === "queued" && maySend ? (
          <>
            {usable.length > 0 ? (
              <details className="ask" data-post={p.id}>
                <summary aria-label={`Edit: ${what}`}>Edit</summary>
                <EditPost post={p} label={`Edit: ${what}`} accounts={usable} save={(e, run) => change(e, at, "Saving the post", run, place, true)} lost={setUnsaved} />
              </details>
            ) : null}
            <details className="ask">
              <summary aria-label={`Cancel: ${what}`}>Cancel</summary>
              <form data-forgets="a button with nothing to type" onSubmit={(e) => change(e, at, "Cancelling", async () => (await api.cancelPost(p.id, { account_id: p.account_id, text: p.text, title: p.title, image_url: p.image_url, link: p.link, publish_at: p.publish_at }), "The post is cancelled."), place)}>
                <p className="muted small">It will not go out. It stays under Earlier posts, where it can be posted again.</p>
                <button type="submit" className="linkish" aria-label={`Yes, cancel it: ${what}`}>
                  Yes, cancel it
                </button>
              </form>
            </details>
          </>
        ) : null}
        {p.posted_again ? <div className="muted small">Posted again as a newer post.</div> : null}
        {again && !p.posted_again && maySend && usable.length > 0 ? (
          <details className="ask">
            <summary aria-label={`${again}: ${what}`}>{again}</summary>
            <PostForm
              label={`${again}: ${what}`}
              button="Post"
              accounts={usable}
              // a time still ahead is kept, so that a cancelled post brought back does not go out at once
              start={{ account_id: p.account_id, text: p.text, title: p.title, image_url: p.image_url, link: p.link, publish_at: p.publish_at && Date.parse(p.publish_at) > Date.now() ? p.publish_at : undefined }}
              send={(e) => change(e, at, "Queueing the post", (form) => queue(form, p.id), place)}
            />
          </details>
        ) : null}
        {/* a post that moved to the other list is answered for in its own list only; a press not taken is said wherever it was made */}
        {answer && (answer.list === list || answer.at !== at) ? <Answer answer={answer} at={at} /> : null}
      </li>
    );
  }

  const listed = (list: string, name: string, posts: SocialPost[]) => (
    <ul className="signing-list" aria-label={name}>
      {withGap(posts, list, (p) => `post:${p.id}`, answer).map((p, i) =>
        p ? (
          row(p, list, i)
        ) : (
          <li key="gone">
            <Answer answer={answer} at={answer!.at} />
          </li>
        ),
      )}
    </ul>
  );

  const waiting = data?.posts.filter((p) => p.state === "queued" || p.state === "sending") ?? [];
  const earlier = data?.posts.filter((p) => p.state !== "queued" && p.state !== "sending") ?? [];

  return (
    <>
      <KeyGate onSet={keyChanged} next="Connect an account, then write a post." account={account} readOnly="A viewer key can read this page. Posting needs an operator or admin key." />
      {unread ? (
        <div className="error">
          <span role="alert">{unread}</span>
          <TryAgain press={() => load(true)} />
        </div>
      ) : null}
      {apiKey && !data && !unread ? <Waiting what="Loading" /> : null}

      {data ? (
        <>
          {maySend ? (
            <section aria-labelledby="write-heading">
              <h2 id="write-heading">Write a post</h2>
              {usable.length === 0 ? <p className="muted">{admin ? "Connect an account below to write a post." : "No account is connected, so nothing can be posted. An admin key connects one."}</p> : null}
              {usable.length > 0 ? <PostForm label="Write a post" button="Post" kept="post" accounts={usable} send={(e) => change(e, "write", "Queueing the post", queue)} /> : null}
              <Answer answer={answer} at="write" />
            </section>
          ) : null}

          <section aria-labelledby="posts-heading">
            <h2 id="posts-heading">Posts</h2>
            {unsaved ? (
              <p className="bad small" role="alert">
                The post is no longer waiting, so your change was not saved. What was in the box: “{unsaved}”{" "}
                <button type="button" className="linkish" onClick={() => setUnsaved("")}>
                  Dismiss
                </button>
              </p>
            ) : null}
            {data.posts.length === 0 ? <p className="empty">Nothing has been posted yet.</p> : null}
            {waiting.length > 0 || answer?.list === "waiting" ? (
              <>
                <h3 className="sub-heading">Waiting to go out, soonest first</h3>
                {listed("waiting", "Waiting posts", waiting)}
              </>
            ) : null}
            {earlier.length > 0 ? (
              <>
                <h3 className="sub-heading">Earlier posts</h3>
                {listed("earlier", "Earlier posts", earlier)}
              </>
            ) : null}
            {data.older ? (
              <button
                type="button"
                className="linkish"
                onClick={(e) => {
                  past.current = (past.current || MORE) + MORE;
                  setAnswer((shown) => (shown?.at === "older:posts" ? null : shown));
                  showOlder(e.currentTarget, "posts", () => load(true, (error) => setAnswer({ at: "older:posts", error })));
                }}
              >
                Show older posts
              </button>
            ) : null}
            <Answer answer={answer} at="older:posts" />
          </section>

          <section aria-labelledby="accounts-heading">
            <h2 id="accounts-heading">Accounts</h2>
            {data.accounts.length === 0 ? <p className="muted">No account is connected yet.</p> : null}
            <ul className="signing-list" aria-label="Accounts">
              {data.accounts.map((a) => (
                <li key={a.id}>
                  <strong>{NAMES[a.network] ?? a.network}</strong> {a.account}
                  {a.connected === false ? <div className="bad small">Not connected. {admin ? "Connect it again below to post to it." : "An admin key connects it again."}</div> : null}
                  {a.connected !== false && a.problem ? <div className="bad small">{a.problem}</div> : null}
                  {admin ? (
                    <details className="ask">
                      <summary aria-label={`Disconnect ${a.account}`}>Disconnect</summary>
                      <form data-forgets="a button with nothing to type" onSubmit={(e) => change(e, "accounts", "Disconnecting", async () => (await api.removeSocial(a.id), `${a.account} is disconnected.`))}>
                        <p className="muted small">Its waiting posts are cancelled.</p>
                        <button type="submit" className="primary" aria-label={`Disconnect it: ${a.account}`}>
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
                ref={draft("social-connect")}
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
                  <div className="field-box" key={`${network}-${f.key}`}>
                    <label className="field">
                      {f.label}
                      <input type={f.secret ? "password" : "text"} name={`field-${f.key}`} autoComplete="off" autoCapitalize="none" spellCheck={false} maxLength={1000} aria-describedby={f.hint ? `social-hint-${f.key}` : undefined} />
                    </label>
                    {f.hint ? (
                      <p className="muted small" id={`social-hint-${f.key}`}>
                        {f.hint}
                      </p>
                    ) : null}
                  </div>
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
