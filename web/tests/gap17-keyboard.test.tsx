// @vitest-environment jsdom
/** The gaps the seventeenth review round found with the keyboard: where the focus goes on a list, what is read out after a tool changes, and rows that read alike. The server is a stand-in. */
import { act, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FocusKeeper } from "@/components/FocusKeeper";
import { CommentsSection } from "@/components/operations/CommentsSection";
import { FirstReads, useLoaded } from "@/components/operations/shared";
import { SigningPanel } from "@/components/SigningPanel";
import { namedDocument } from "@/lib/esign";

const calls = vi.hoisted(() => ({ me: vi.fn(), signing: vi.fn(), comments: vi.fn() }));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...calls } };
});
vi.mock("next/link", () => ({ default: (props: React.AnchorHTMLAttributes<HTMLAnchorElement>) => <a {...props} /> }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let announcer: HTMLDivElement;
let root: Root;

beforeEach(() => {
  window.localStorage.clear();
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  calls.me.mockResolvedValue({ role: "admin", account: "Alpha Outfitters", slug: "alpha", downloads: true });
  announcer = document.createElement("div");
  announcer.id = "announcer";
  host = document.createElement("div");
  document.body.append(announcer, host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  announcer.remove();
});

const settle = async () => act(async () => new Promise((done) => setTimeout(done, 120)));
const mount = async (node: React.ReactNode) => {
  await act(async () => root.render(node));
  await settle();
};
const named = (name: string) => [...host.querySelectorAll<HTMLElement>("button, summary")].find((c) => (c.getAttribute("aria-label") ?? c.textContent?.trim()) === name);
const press = async (name: string) => {
  const control = named(name);
  expect(control, name).toBeDefined();
  await act(async () => {
    control!.focus();
    control!.click();
  });
  await settle();
};

describe("a row taken off a list", () => {
  function List() {
    const [rows, setRows] = useState(["one", "two", "three"]);
    return (
      <main>
        <FocusKeeper />
        <h1>Page</h1>
        <section>
          <h2>Rows</h2>
          <ul>
            {rows.map((row) => (
              <li key={row}>
                <strong>{row}</strong>
                <button type="button" onClick={() => setRows((all) => all.filter((other) => other !== row))}>{`Remove ${row}`}</button>
              </li>
            ))}
          </ul>
        </section>
      </main>
    );
  }

  it("leaves the keyboard on the row that moved into its place, or the one before at the end, and on the heading when none is left", async () => {
    await mount(<List />);
    await press("Remove two");
    expect(document.activeElement?.tagName).toBe("LI");
    expect(document.activeElement?.textContent).toContain("three");
    await press("Remove three");
    expect(document.activeElement?.textContent).toContain("one");
    await press("Remove one");
    expect(document.activeElement?.tagName).toBe("H2");
  });

  it("stays on a row that only lost the control that was pressed", async () => {
    function Revokes() {
      const [revoked, setRevoked] = useState(false);
      return (
        <section>
          <FocusKeeper />
          <h2>Keys</h2>
          <ul>
            <li>
              <strong>demo key</strong>
              {revoked ? " Revoked." : <button type="button" onClick={() => setRevoked(true)}>Revoke</button>}
            </li>
          </ul>
        </section>
      );
    }
    await mount(<Revokes />);
    await press("Revoke");
    expect(document.activeElement?.tagName).toBe("LI");
  });
});

describe("page comments", () => {
  const waiting = (id: string, message: string) => ({ comment_id: id, message, reason: "no rule covers it", suggested: null, suggested_reply: null, author: "Someone", written_at: "2026-12-30T01:00:00Z", permalink: "", post_message: `Post ${id}`, created_at: "2026-12-30T01:00:00Z" });

  it("tells two done comments with the same words apart by their post", async () => {
    const done = (id: string) => ({ action: "LEAVE", comment_id: id, state: "done", at: "2026-12-30T02:00:00+00:00", message: "How much is this?", reply: null, error: null, author: "Someone", written_at: "2026-12-30T01:00:00Z", post_message: `Post ${id}` });
    calls.comments.mockResolvedValue({ rules: {}, auto: false, queue: [waiting("c3", "Hello")], waiting: 1, done: [done("a"), done("b")] });
    await mount(<CommentsSection canRun canSetUp={false} />);
    const names = [...host.querySelectorAll("button")].map((b) => b.getAttribute("aria-label") ?? "").filter((n) => n.startsWith("Put it back"));
    expect(names).toHaveLength(2);
    expect(new Set(names).size).toBe(2);
    expect(host.textContent).toContain('on the post "Post a"');
  });
});

describe("a section that mounts again", () => {
  it("is read without saying Loading over what is being said", async () => {
    let answer: (value: string) => void = () => undefined;
    const read = () => new Promise<string>((done) => (answer = done));
    function Section() {
      const { data } = useLoaded(read);
      return <p>{data ?? ""}</p>;
    }
    const page = (version: number) => (
      <FirstReads>
        <Section key={version} />
      </FirstReads>
    );
    await mount(page(0));
    expect(announcer.textContent).toBe("Loading.");
    await act(async () => answer("first"));
    await settle();
    announcer.textContent = "Klaviyo is connected.";
    await mount(page(1));
    expect(host.textContent).toContain("Loading.");
    expect(announcer.textContent).toBe("Klaviyo is connected.");
  });
});

describe("the same file sent twice to one signer", () => {
  it("numbers the two requests, on screen and in what their controls are called", async () => {
    const request = { document_name: "Service agreement.txt", signer_name: "Ana Reyes", signer_email: "ana@example.com", status: "pending", created_at: "2026-12-30T01:00:00Z", expires_at: "2027-01-02T01:00:00Z", client_link: null };
    calls.signing.mockResolvedValue({ requests: [{ ...request, id: "r1" }, { ...request, id: "r2" }] });
    await mount(<SigningPanel />);
    expect(named("Withdraw request for Service agreement.txt (1 of 2), sent to Ana Reyes")).toBeDefined();
    expect(named("Withdraw request for Service agreement.txt (2 of 2), sent to Ana Reyes")).toBeDefined();
    expect(host.textContent).toContain("Service agreement.txt (2 of 2)");
  });

  it("gives each the number the client's own page gives it, though the list is newest first", async () => {
    const request = { document_name: "contract.txt", signer_name: "Ana Reyes", signer_email: "ana@example.com", status: "pending", expires_at: "2027-01-02T01:00:00Z", client_link: null };
    const rows = [
      { ...request, id: "new", created_at: "2026-12-30T02:00:00Z" },
      { ...request, id: "old", created_at: "2026-12-30T01:00:00Z" },
    ] as unknown as Parameters<typeof namedDocument>[1];
    calls.signing.mockResolvedValue({ requests: rows });
    await mount(<SigningPanel />);
    const shown = [...host.querySelectorAll(".signing-list li > strong")].map((s) => s.textContent);
    expect(shown).toEqual(["contract.txt (2 of 2)", "contract.txt (1 of 2)"]);
    expect(shown).toEqual(rows.map((row) => namedDocument(row, rows)));
  });
});
