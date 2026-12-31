// @vitest-environment jsdom
/** The waiting comments: told apart when two say the same, and all reachable when more wait than are listed. */
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const calls = vi.hoisted(() => ({ comments: vi.fn(), sweepComments: vi.fn(), resolveComment: vi.fn(), saveCommentRules: vi.fn(), unhideComment: vi.fn(), reopenComment: vi.fn() }));
vi.mock("@/lib/api", async (original) => ({ ...(await original<typeof import("@/lib/api")>()), api: calls }));

import { CommentsSection } from "@/components/operations/CommentsSection";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const comment = (id: string, author: string) => ({
  comment_id: id, message: "How much is this?", reason: "no rule covers it", suggested: null, suggested_reply: null,
  author, written_at: null, permalink: null, post_message: null, created_at: "2026-12-31T00:00:00+00:00",
});

let root: Root;
let box: HTMLDivElement;
const settle = () => act(async () => new Promise((done) => setTimeout(done, 0)));

beforeEach(async () => {
  calls.comments.mockImplementation(async (all?: boolean) => ({ rules: {}, auto: false, done: [{ action: "LEAVE", comment_id: "c9", state: "done", at: "2026-12-31T00:00:00+00:00", message: "Is there parking?", reply: null, error: null }], waiting: 3, queue: [comment("c1", "Ana Reyes"), comment("c2", "Ben Cruz"), ...(all ? [comment("c3", "Cy Lim")] : [])] }));
  box = document.body.appendChild(document.createElement("div"));
  root = createRoot(box);
  await act(async () => root.render(createElement(CommentsSection, { canRun: true, canSetUp: false })));
  await settle();
});

afterEach(async () => {
  await act(async () => root.unmount());
  box.remove();
  vi.clearAllMocks();
});

describe("the waiting comments", () => {
  it("names the controls of two comments with the same words by who wrote each", () => {
    const names = [...box.querySelectorAll('button[aria-label^="Delete it for good"]')].map((b) => b.getAttribute("aria-label"));
    expect(names).toEqual(["Delete it for good: How much is this? (1 of 2, Ana Reyes)", "Delete it for good: How much is this? (2 of 2, Ben Cruz)"]);
  });

  it("puts a comment that was left back in the list", async () => {
    calls.reopenComment.mockResolvedValue({ done: true, message: "It waits in the list again." });
    expect(box.textContent).toContain("Left as it is Is there parking?");
    await act(async () => box.querySelector<HTMLButtonElement>('button[aria-label="Put it back in the list: Is there parking?"]')!.click());
    await settle();
    expect(calls.reopenComment).toHaveBeenCalledWith("c9");
    expect(box.textContent).toContain("It waits in the list again: Is there parking?");
  });

  it("says how many wait and lists them all when asked", async () => {
    expect(box.textContent).toContain("3 comments are waiting; the newest 2 are listed.");
    await act(async () => [...box.querySelectorAll("button")].find((b) => b.textContent === "Show them all")!.click());
    await settle();
    expect(calls.comments).toHaveBeenLastCalledWith(true);
    expect(box.textContent).toContain("Cy Lim");
    expect(box.textContent).not.toContain("are listed.");
  });
});
