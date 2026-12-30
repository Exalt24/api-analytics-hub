"use client";

import { type FormEvent } from "react";
import { api, ApiError, type CommentRules, type QueuedComment } from "@/lib/api";
import { Said, useChange, useLoaded, type Change } from "./shared";

const list = (text: string) =>
  text
    .split(",")
    .map((w) => w.trim())
    .filter(Boolean);

/** Reply rules as lines: `name | keyword, keyword | the reply`. */
function replyRules(text: string): NonNullable<CommentRules["reply_rules"]> {
  return text
    .split("\n")
    .filter((line) => line.trim())
    .map((line) => {
      const [name, keywords, ...reply] = line.split("|");
      if (!reply.length || !name.trim() || !reply.join("|").trim()) throw new ApiError(422, "Each reply rule is: name | keywords | reply.");
      return { name: name.trim(), keywords: list(keywords), reply: reply.join("|").trim() };
    });
}

function Queued({ comment, change, canRun }: { comment: QueuedComment; change: Change; canRun: boolean }) {
  const answer = (action: "reply" | "hide" | "delete" | "leave", text: string | null) =>
    void change.run("Sending to the Page", async () => {
      if (action === "reply" && !text?.trim()) throw new ApiError(422, "Write the reply first.");
      const done = await api.resolveComment(comment.comment_id, action, text);
      return `Comment ${comment.comment_id}: ${(done.status ?? "done").toLowerCase()}.`;
    });

  return (
    <li>
      <strong>{comment.message || "(no text)"}</strong>
      <div className="muted small">
        {comment.reason}
        {comment.suggested && comment.suggested !== "review" ? `. Suggested: ${comment.suggested}` : ""}
      </div>
      {canRun ? (
        <>
          <details className="ask">
            <summary aria-label={`Reply to ${comment.comment_id}`}>Reply</summary>
            <form
              className="signing-form"
              aria-label={`Reply to comment ${comment.comment_id}`}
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
              <button type="submit" className="primary">
                Post reply
              </button>
            </form>
          </details>
          <details className="ask">
            <summary aria-label={`Hide or delete ${comment.comment_id}`}>Hide or delete</summary>
            <button type="button" className="linkish" onClick={() => answer("hide", null)}>
              Hide it
            </button>
            <button type="button" className="linkish" onClick={() => answer("delete", null)}>
              Delete it for good
            </button>
          </details>
          <button type="button" className="linkish" aria-label={`Leave ${comment.comment_id}`} onClick={() => answer("leave", null)}>
            Leave it
          </button>
        </>
      ) : null}
    </li>
  );
}

export function CommentsSection({ canRun, canSetUp }: { canRun: boolean; canSetUp: boolean }) {
  const { data, error, reload } = useLoaded(api.comments);
  const change = useChange(reload);

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const filled = new FormData(event.currentTarget);
    const text = (name: string) => String(filled.get(name) ?? "");
    const auto = filled.get("auto") === "on";
    void change.run("Saving the rules", async () => {
      const rules = { reply_rules: replyRules(text("reply_rules")), hide_keywords: list(text("hide_keywords")), review_keywords: list(text("review_keywords")), hide_links: filled.get("hide_links") === "on" };
      await api.saveCommentRules(rules, auto);
      return auto ? "Saved. Replies and hides now happen without asking." : "Saved. Every change to the Page waits for you.";
    });
  }

  const rules = data?.rules ?? {};

  return (
    <section data-focus-home aria-labelledby="comments-heading">
      <h2 id="comments-heading">Page comments</h2>
      {data && canSetUp ? (
        <details className="ask">
          <summary>Rules</summary>
          <form className="signing-form" aria-label="Comment rules" onSubmit={save} noValidate key={JSON.stringify(rules)}>
            <label className="field">
              Reply rules, one per line: name | keywords | reply
              <textarea name="reply_rules" rows={4} cols={60} defaultValue={(rules.reply_rules ?? []).map((r) => `${r.name} | ${r.keywords.join(", ")} | ${r.reply}`).join("\n")} />
            </label>
            <label className="field">
              Hide when a comment says
              <input name="hide_keywords" defaultValue={(rules.hide_keywords ?? []).join(", ")} />
            </label>
            <label className="field">
              Always leave to a person when it says
              <input name="review_keywords" defaultValue={(rules.review_keywords ?? []).join(", ")} />
            </label>
            <label className="check">
              <input type="checkbox" name="hide_links" defaultChecked={rules.hide_links ?? true} /> Hide comments with links
            </label>
            <label className="check">
              <input type="checkbox" name="auto" defaultChecked={data.auto} /> Reply and hide without asking me
            </label>
            <button type="submit" className="primary">
              Save rules
            </button>
          </form>
        </details>
      ) : null}
      {canRun ? (
        <button
          type="button"
          className="linkish"
          onClick={() =>
            void change.run("Reading the comments", async () => {
              const done = await api.sweepComments();
              return `Comments waiting for you: ${done.outcomes.QUEUED ?? 0} new.`;
            })
          }
        >
          Read the comments now
        </button>
      ) : null}
      {data && data.queue.length === 0 ? <p className="empty">No comment is waiting.</p> : null}
      <ul className="signing-list" aria-label="Comments waiting">
        {data?.queue.map((c) => (
          <Queued key={c.comment_id} comment={c} change={change} canRun={canRun} />
        ))}
      </ul>
      <Said change={change} loadError={error} />
    </section>
  );
}
