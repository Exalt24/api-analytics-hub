// @vitest-environment jsdom
/** Typed words in a form that makes something are still there after a trip to another page; a password, another key's words and sent ones are not. */
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PublishPanel } from "@/components/PublishPanel";
import { SigningPanel } from "@/components/SigningPanel";
import { TextingPanel } from "@/components/TextingPanel";
import { draft, editDraft, forgetDrafts, useKept } from "@/lib/drafts";
import { recalculated } from "@/lib/inventory/notice";

const server = vi.hoisted(() => ({ me: vi.fn(), texting: vi.fn(), sendText: vi.fn(), countSegments: vi.fn(), social: vi.fn(), signing: vi.fn() }));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...server } };
});

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  for (const mock of Object.values(server)) mock.mockReset();
  server.me.mockResolvedValue({ role: "admin", account: "Alpha Outfitters", slug: "alpha" });
  server.texting.mockResolvedValue({ can_send: true, brands: [], campaigns: [], numbers: [{ number: "+15550000001", campaign_id: "visits" }], opt_ins: 1, opt_outs: 0, messages: [], inbound: [] });
  server.social.mockResolvedValue({ can_connect: true, networks: {}, accounts: [{ id: "a1", network: "bluesky", account: "alpha.bsky.social", connected: true }], posts: [] });
  server.signing.mockResolvedValue({ requests: [] });
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
});

async function visit(page: ReactNode) {
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  await act(async () => root.render(page));
  await act(async () => undefined);
}

/** Another page and back: everything drawn goes, and is drawn again. */
async function leaveAndReturn(page: ReactNode) {
  act(() => root.unmount());
  host.remove();
  await visit(page);
}

const box = (name: string, within = "form") => host.querySelector<HTMLInputElement>(`${within} [name="${name}"]`) as HTMLInputElement;
function type(input: HTMLInputElement, value: string) {
  input.value = value;
  act(() => void input.dispatchEvent(new Event("input", { bubbles: true })));
}
const press = async (words: string) => {
  await act(async () => [...host.querySelectorAll("button")].find((b) => b.textContent === words)?.click());
  await act(async () => undefined);
};

describe("a text being written", () => {
  it("is still in its boxes after another page", async () => {
    await visit(<TextingPanel />);
    type(box("to"), "+15551234567");
    type(box("text"), "See you at ten.");
    await leaveAndReturn(<TextingPanel />);
    expect(box("to").value).toBe("+15551234567");
    expect(box("text").value).toBe("See you at ten.");
  });

  it("is not kept once it was sent, and is kept when it was not", async () => {
    server.sendText.mockRejectedValueOnce(new Error("no")).mockResolvedValue({ state: "queued", segments: 1, already: false });
    await visit(<TextingPanel />);
    type(box("to"), "+15551234567");
    type(box("text"), "See you at ten.");
    await press("Send");
    await leaveAndReturn(<TextingPanel />);
    expect(box("text").value).toBe("See you at ten.");
    await press("Send");
    await leaveAndReturn(<TextingPanel />);
    expect(box("text").value).toBe("");
    expect(box("to").value).toBe("");
  });

  it("is never shown under another key, and signing out forgets it", async () => {
    await visit(<TextingPanel />);
    type(box("text"), "Only for Alpha.");
    window.localStorage.setItem("apiKey", "aah_admin_key_2");
    await leaveAndReturn(<TextingPanel />);
    expect(box("text").value).toBe("");
    window.localStorage.setItem("apiKey", "aah_admin_key_1");
    await leaveAndReturn(<TextingPanel />);
    type(box("text"), "Again.");
    forgetDrafts();
    await leaveAndReturn(<TextingPanel />);
    expect(box("text").value).toBe("");
  });

  it("writes down neither a password nor the key", () => {
    const form = document.createElement("form");
    form.innerHTML = '<input name="who" /><input name="secret" type="password" />';
    draft("check")(form);
    type(form.elements.namedItem("who") as HTMLInputElement, "Sam");
    type(form.elements.namedItem("secret") as HTMLInputElement, "hunter2");
    const kept = JSON.stringify({ ...window.sessionStorage });
    expect(kept).toContain("Sam");
    expect(kept).not.toContain("hunter2");
    expect(kept).not.toContain("aah_admin_key_1");
    host = document.createElement("div");
    root = createRoot(host);
  });
});

describe("a post being written", () => {
  const write = 'form[aria-label="Write a post"]';

  it("is still in its boxes after another page, and says how long Bluesky counts it", async () => {
    await visit(<PublishPanel />);
    type(box("text", write), "a".repeat(296) + " \u{1F468}‍\u{1F469}‍\u{1F467}");
    expect(host.textContent).toContain("298 of 300 characters for Bluesky");
    type(box("link", write), "https://example.com");
    expect(host.textContent).toContain("318 of 300 characters for Bluesky, 18 over");
    await leaveAndReturn(<PublishPanel />);
    expect(box("link", write).value).toBe("https://example.com");
    expect(box("text", write).value.startsWith("aaa")).toBe(true);
    expect(host.textContent).toContain("318 of 300 characters for Bluesky, 18 over");
  });
});

describe("a signing request being filled", () => {
  it("keeps what was typed and asks for the document again", async () => {
    await visit(<SigningPanel />);
    type(box("name"), "Sam Reyes");
    type(box("email"), "sam@example.com");
    const file = box("file");
    Object.defineProperty(file, "files", { configurable: true, value: [new File(["x"], "contract.pdf")] });
    act(() => void file.dispatchEvent(new Event("change", { bubbles: true })));
    await leaveAndReturn(<SigningPanel />);
    expect(box("name").value).toBe("Sam Reyes");
    expect(box("email").value).toBe("sam@example.com");
    expect(box("days").value).toBe("3");
    expect(host.textContent).toContain("Choose the document again: contract.pdf.");
  });
});

describe("a notice that asks for a recalculation", () => {
  it("loses only that request once something else recalculated", () => {
    expect(recalculated("Harbor Textiles: receipt recorded. Press Recalculate plan to update the run-out dates and suggested quantities.")).toBe("Harbor Textiles: receipt recorded.");
    expect(recalculated("Promotion put back. Press Recalculate plan to use it.")).toBe("Promotion put back.");
    expect(recalculated("Saved plan.csv")).toBe("Saved plan.csv");
    expect(recalculated(undefined)).toBeUndefined();
  });
});

describe("a form that changes what is already held", () => {
  const page = (held: string) => (
    <form ref={editDraft("test-edit")} key={held}>
      <input name="first" defaultValue={held} />
      <input name="second" defaultValue="second held" />
    </form>
  );

  it("shows what is held now in every box that was not changed", async () => {
    await visit(page("old"));
    type(box("second"), "typed");
    // somebody else changed the first box while the person was away
    await leaveAndReturn(page("new"));
    expect(box("first").value).toBe("new");
    expect(box("second").value).toBe("typed");
  });

  it("keeps nothing once a box is back to what is held", async () => {
    await visit(page("old"));
    type(box("first"), "changed");
    type(box("first"), "old");
    await leaveAndReturn(page("newer"));
    expect(box("first").value).toBe("newer");
  });
});

describe("a box React holds", () => {
  let send: () => () => void;
  function Held() {
    const [words, setWords, hold] = useKept("test-held", "");
    send = hold;
    return (
      <form data-kept="state">
        <input name="words" value={words} onChange={(e) => setWords(e.target.value)} />
      </form>
    );
  }
  /** React reads its own record of a box, so the value is set the way a keystroke sets it. */
  const typeInReact = (input: HTMLInputElement, value: string) =>
    act(() => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set?.call(input, value);
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });

  it("is filled again on return, and not while its words are on their way", async () => {
    await visit(<Held />);
    typeInReact(box("words"), "half a thought");
    await leaveAndReturn(<Held />);
    expect(box("words").value).toBe("half a thought");
    let refused: () => void = () => undefined;
    act(() => {
      refused = send();
    });
    await leaveAndReturn(<Held />);
    expect(box("words").value).toBe("");
    // a send that was refused writes the words down again
    typeInReact(box("words"), "again");
    act(() => {
      refused = send();
      refused();
    });
    await leaveAndReturn(<Held />);
    expect(box("words").value).toBe("again");
  });
});
