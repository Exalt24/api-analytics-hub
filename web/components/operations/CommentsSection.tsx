"use client";

import { type FormEvent, useRef, useState } from "react";
import { api, ApiError, type CommentOutcome, type CommentRules, type DoneComment, type QueuedComment } from "@/lib/api";
import { useChangedElsewhere } from "@/lib/changed";
import { moment, shortWords } from "@/lib/messages";
import { linesFor, takeNewer } from "@/lib/boxes";
import { Said, useChange, useLoaded, type Change } from "./shared";
import { draft, editDraft } from "@/lib/drafts";

const list = (text: string) =>
  text
    .split(/[,\n]/)
    .map((w) => w.trim())
    .filter(Boolean);

const short = (message: string | null) => shortWords(message, "the comment with no text");

/** Reply rules as lines: `name | keyword, keyword | the reply`. */
function replyRules(text: string): NonNullable<CommentRules["reply_rules"]> {
  return text
    .split("\n")
    .filter((line) => line.trim())
    .map((line) => {
      const [name, keywords, ...reply] = line.split("|");
      if (!reply.length || !name.trim() || !reply.join("|").trim()) throw new ApiError(422, "Each reply rule is: name | keywords | reply.", ["reply_rules"]);
      return { name: name.trim(), keywords: list(keywords), reply: reply.join("|").trim() };
    });
}

/**
 * One change to the Page about one comment. A write that did not happen is said beside the comment, as an error, and nothing typed is cleared; the sentence
 * returned is the success note, empty when there is none.
 */
async function written(outcome: Promise<CommentOutcome>, words: string, refused: (problem: string) => void, reload: () => Promise<unknown>): Promise<string> {
  refused("");
  const out = await outcome;
  if (!out.done) {
    refused(out.message ?? "Nothing was done on the Page.");
    await reload();
    return "";
  }
  return `${(out.message ?? "Done.").replace(/\.$/, "")}: ${words}`;
}

/** Who wrote it, when and on which post, as far as the Page said. */
type Told = Pick<DoneComment, "message" | "author" | "written_at" | "post_message">;

function about(comment: Told): string {
  const at = new Date(comment.written_at ?? "");
  const when = Number.isNaN(at.getTime()) ? "" : new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }).format(at);
  return [comment.author, when, comment.post_message ? `on the post "${shortWords(comment.post_message, "")}"` : ""].filter(Boolean).join(", ");
}

/** The words a comment's controls are named by: with its number, writer and post when another in the same list says the same. */
function calledBy<T extends Told>(comment: T, queue: T[]): string {
  const words = short(comment.message);
  const same = queue.filter((other) => short(other.message) === words);
  if (same.length < 2) return words;
  const told = about(comment);
  return `${words} (${same.indexOf(comment) + 1} of ${same.length}${told ? `, ${told}` : ""})`;
}

function Queued({ comment, words, change, canRun, reload }: { comment: QueuedComment; words: string; change: Change; canRun: boolean; reload: () => Promise<unknown> }) {
  const [problem, setProblem] = useState("");
  const answer = (action: "reply" | "hide" | "delete" | "leave", text: string | null) =>
    // leaving one writes nothing to the Page, and an empty reply is refused before anything is sent
    void change.run(action === "leave" ? "Taking it off the list" : action === "reply" && !text?.trim() ? "Checking the reply" : "Sending to the Page", async () => {
      if (action === "reply" && !text?.trim()) throw new ApiError(422, "Write the reply first.");
      return written(api.resolveComment(comment.comment_id, action, text), words, setProblem, reload);
    });

  return (
    <li>
      <strong>{comment.message || "(no text)"}</strong>
      {about(comment) || comment.permalink?.startsWith("https://") ? (
        <div className="muted small">
          {about(comment)}
          {comment.permalink?.startsWith("https://") ? (
            <>
              {" "}
              <a href={comment.permalink} rel="noreferrer" target="_blank" aria-label={`Open on Facebook: ${words}`}>
                Open on Facebook
              </a>
            </>
          ) : null}
        </div>
      ) : null}
      <div className="muted small">
        {comment.reason}
        {comment.suggested && comment.suggested !== "review" ? `. Suggested: ${comment.suggested}` : ""}
      </div>
      {problem ? (
        <div className="error" role="alert">
          {problem}
        </div>
      ) : null}
      {canRun ? (
        <>
          <details className="ask">
            <summary aria-label={`Reply: ${words}`}>Reply</summary>
            <form
              className="signing-form"
              aria-label={`Reply to comment: ${words}`} ref={draft(`reply-${comment.comment_id}`)}
              onSubmit={(e) => {
                e.preventDefault();
                answer("reply", String(new FormData(e.currentTarget).get("text") ?? ""));
              }}
              noValidate
            >
              <label className="field">
                Your reply, shown publicly
                <textarea name="text" rows={3} maxLength={2000} defaultValue={comment.suggested_reply ?? ""} />
              </label>
              <button type="submit" className="primary" aria-label={`Post reply: ${words}`}>
                Post reply
              </button>
            </form>
          </details>
          <details className="ask">
            <summary aria-label={`Hide or delete: ${words}`}>Hide or delete</summary>
            <button type="button" className="linkish" aria-label={`Hide it: ${words}`} onClick={() => answer("hide", null)}>
              Hide it
            </button>
            <button type="button" className="linkish" aria-label={`Delete it for good: ${words}`} onClick={() => answer("delete", null)}>
              Delete it for good
            </button>
          </details>
          <button type="button" className="linkish" aria-label={`Leave it: ${words}`} onClick={() => answer("leave", null)}>
            Leave it
          </button>
        </>
      ) : null}
    </li>
  );
}

/** What the hub did on the Page to one comment, in words. */
function did(d: DoneComment): string {
  const reply = d.action === "REPLY";
  if (d.action === "LEAVE") return "Left as it is";
  if (d.state === "unhidden") return "Hidden, then shown again";
  if (d.state === "failed") return reply ? "Reply not posted" : "Not hidden";
  if (d.state !== "done") return reply ? "Reply not confirmed" : "Not confirmed";
  if (reply) return "Replied";
  return d.action === "DELETE" ? "Deleted" : "Hidden";
}

function Done({ entry, words, change, canRun, reload }: { entry: DoneComment; words: string; change: Change; canRun: boolean; reload: () => Promise<unknown> }) {
  const [problem, setProblem] = useState("");
  return (
    <li>
      <strong>{did(entry)}</strong> {entry.message ?? "(no text)"}
      {entry.reply && entry.state === "done" ? <div className="small">Reply: {entry.reply}</div> : null}
      {entry.error ? <div className="bad small">{entry.error}</div> : null}
      <div className="muted small">{[about(entry), moment(entry.at)].filter(Boolean).join(". ")}</div>
      {problem ? (
        <div className="error" role="alert">
          {problem}
        </div>
      ) : null}
      {canRun && entry.action === "HIDE" && entry.state === "done" ? (
        <button
          type="button"
          className="linkish"
          aria-label={`Show it again: ${words}`}
          onClick={() => void change.run("Showing the comment", () => written(api.unhideComment(entry.comment_id), words, setProblem, reload))}
        >
          Show it again
        </button>
      ) : null}
      {canRun && (entry.action === "LEAVE" || (entry.action === "HIDE" && entry.state === "unhidden")) ? (
        <button
          type="button"
          className="linkish"
          aria-label={`Put it back in the list: ${words}`}
          onClick={() => void change.run("Putting it back", () => written(api.reopenComment(entry.comment_id), words, setProblem, reload))}
        >
          Put it back in the list
        </button>
      ) : null}
    </li>
  );
}

const lines = (rules: CommentRules) => (rules.reply_rules ?? []).map((r) => `${r.name} | ${r.keywords.join(", ")} | ${r.reply}`).join("\n");
const boxesOf = (rules: CommentRules, auto: boolean) => ({
  reply_rules: lines(rules),
  hide_keywords: (rules.hide_keywords ?? []).join(", "),
  review_keywords: (rules.review_keywords ?? []).join(", "),
  hide_links: rules.hide_links ?? true,
  auto,
});

/**
 * The reply rules. What the boxes were drawn from goes with the save, so that one made from an old screen cannot put the rules back, or turn
 * automatic writing on again, after someone else changed them.
 */
function RulesForm({ rules, auto, change }: { rules: CommentRules; auto: boolean; change: Change }) {
  const [drawn, setDrawn] = useState(() => ({ rules, auto }));
  const boxes = boxesOf(drawn.rules, drawn.auto);

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const filled = new FormData(form);
    const text = (name: string) => String(filled.get(name) ?? "");
    const writes = filled.get("auto") === "on";
    void change.run("Saving the rules", async () => {
      const sent = { reply_rules: replyRules(text("reply_rules")), hide_keywords: list(text("hide_keywords")), review_keywords: list(text("review_keywords")), hide_links: filled.get("hide_links") === "on" };
      try {
        await api.saveCommentRules(sent, writes, drawn);
      } catch (err) {
        if (err instanceof ApiError && err.status === 409) {
          const now = await api.comments();
          takeNewer(form, boxes, boxesOf(now.rules ?? {}, now.auto));
          setDrawn({ rules: now.rules ?? {}, auto: now.auto });
        }
        throw err;
      }
      setDrawn({ rules: sent, auto: writes });
      return writes ? "Saved. Replies and hides now happen without asking." : "Saved. Every change to the Page waits for you.";
    });
  }

  return (
    <form ref={editDraft("comment-rules")} className="signing-form" aria-label="Comment rules" onSubmit={save} noValidate>
      <label className="field">
        Reply rules, one per line: name | keywords | reply
        <textarea name="reply_rules" rows={4} cols={60} defaultValue={boxes.reply_rules} />
      </label>
      <label className="field">
        Hide when a comment says
        <textarea className="grows" name="hide_keywords" rows={linesFor(boxes.hide_keywords)} defaultValue={boxes.hide_keywords} />
      </label>
      <label className="field">
        Always leave to a person when it says
        <textarea className="grows" name="review_keywords" rows={linesFor(boxes.review_keywords)} defaultValue={boxes.review_keywords} />
      </label>
      <label className="check">
        <input type="checkbox" name="hide_links" defaultChecked={boxes.hide_links} /> Hide comments with links
      </label>
      <label className="check">
        <input type="checkbox" name="auto" defaultChecked={boxes.auto} /> Reply and hide without asking me
      </label>
      <button type="submit" className="primary">
        Save rules
      </button>
    </form>
  );
}

export function CommentsSection({ canRun, canSetUp }: { canRun: boolean; canSetUp: boolean }) {
  // all the waiting ones once they are asked for, and at every reading after that
  const all = useRef(false);
  const { data, error, reload } = useLoaded(() => (all.current ? api.comments(true) : api.comments()));
  useChangedElsewhere("connected", reload);
  const change = useChange(reload);

  const rules = data?.rules ?? {};

  return (
    <section data-focus-home aria-labelledby="comments-heading">
      <h2 id="comments-heading" tabIndex={-1}>Page comments</h2>
      {data && canSetUp ? (
        <details className="ask">
          <summary>Rules</summary>
          <RulesForm rules={rules} auto={data.auto} change={change} />
        </details>
      ) : null}
      {canRun ? (
        <button
          type="button"
          className="linkish"
          onClick={() =>
            void change.run("Reading the comments", async () => {
              const { outcomes } = await api.sweepComments();
              const acted = [outcomes.REPLIED ? `replied to ${outcomes.REPLIED}` : "", outcomes.HIDDEN ? `hidden ${outcomes.HIDDEN}` : ""].filter(Boolean).join(", ");
              // counted after the read: the rules may have just answered some of those that were waiting
              const now = await api.comments();
              const held = now.waiting ?? now.queue.length;
              const found = outcomes.QUEUED ?? 0;
              const said = found || !held ? `Comments waiting for you: ${found} new.` : `No new comments. ${held} still ${held === 1 ? "waits" : "wait"} for you.`;
              const gone = outcomes.GONE ? ` Taken off the list, no longer on the Page: ${outcomes.GONE}.` : "";
              const dealt = outcomes.ANSWERED ? ` Taken off the list, answered or hidden on Facebook: ${outcomes.ANSWERED}.` : "";
              return `${said}${acted ? ` Done by the rules: ${acted}.` : ""}${gone}${dealt}`;
            })
          }
        >
          Read the comments now
        </button>
      ) : null}
      {data && data.queue.length === 0 ? <p className="empty">No comment is waiting.</p> : null}
      {data && (data.waiting ?? 0) > data.queue.length ? (
        <p className="muted small">
          {data.waiting} comments are waiting; the newest {data.queue.length} are listed.{" "}
          {all.current ? null : (
            <button
              type="button"
              className="linkish"
              onClick={() => {
                all.current = true;
                void reload(true);
              }}
            >
              Show them all
            </button>
          )}
        </p>
      ) : null}
      <ul className="signing-list" aria-label="Comments waiting">
        {data?.queue.map((c) => (
          <Queued key={c.comment_id} comment={c} words={calledBy(c, data.queue)} change={change} canRun={canRun} reload={reload} />
        ))}
      </ul>
      {data && data.done.length > 0 ? (
        <>
          <h3 className="sub-heading">Done on the Page</h3>
          <ul className="signing-list" aria-label="Done on the Page">
            {data.done.map((d) => (
              <Done key={`${d.action} ${d.comment_id}`} entry={d} words={calledBy(d, data.done)} change={change} canRun={canRun} reload={reload} />
            ))}
          </ul>
        </>
      ) : null}
      <Said change={change} loadError={error} />
    </section>
  );
}
