// @vitest-environment jsdom
/** What was asked of one account says nothing, saves nothing and locks nothing once another account's key is in use. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MonthlyEmail } from "@/components/MonthlyEmail";
import { PostsFailed } from "@/components/PostsFailed";
import { SigningPanel } from "@/components/SigningPanel";
import { usePress } from "@/lib/press";

const server = vi.hoisted(() => ({ me: vi.fn(), mailSchedule: vi.fn(), downloadDeck: vi.fn(), signing: vi.fn(), withdrawSigning: vi.fn(), social: vi.fn() }));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...server } };
});
const saved = vi.hoisted(() => ({ saveBlob: vi.fn() }));
vi.mock("@/lib/report/download", async (original) => ({ ...(await original<typeof import("@/lib/report/download")>()), ...saved }));
vi.mock("next/link", () => ({ default: (props: React.AnchorHTMLAttributes<HTMLAnchorElement>) => <a {...props} /> }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;

beforeEach(() => {
  const announcer = document.createElement("div");
  announcer.id = "announcer";
  host = document.createElement("div");
  document.body.append(announcer, host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  document.getElementById("announcer")?.remove();
});

describe("a press still waiting when the account is switched", () => {
  function later<T>() {
    let give: (value: T) => void = () => undefined;
    const promise = new Promise<T>((resolve) => (give = resolve));
    return { promise, give };
  }

  it("drops the late answer and lets the new account press at once", async () => {
    let hook: ReturnType<typeof usePress> | undefined;
    const after = vi.fn(async () => undefined);
    function Probe({ whose }: { whose: string }) {
      hook = usePress(after, whose);
      return <p>{hook.answer?.done ?? hook.answer?.doing ?? ""}</p>;
    }
    const first = later<string>();
    const second = later<string>();
    const asked = vi.fn(() => second.promise);

    await act(async () => root.render(<Probe whose="alpha" />));
    await act(async () => void hook!.press("send", null, "Queueing", () => first.promise));
    await act(async () => root.render(<Probe whose="bravo" />));
    await act(async () => hook!.setAnswer(null));
    await act(async () => void hook!.press("stop", null, "Recording", asked));
    expect(asked, "the press on the new account was swallowed").toHaveBeenCalled();

    await act(async () => first.give("Queued as 1 segment."));
    expect(host.textContent).toBe("Recording");
    expect(document.getElementById("announcer")!.textContent).not.toContain("Queued");
    expect(after).not.toHaveBeenCalled();

    // and the old press ending has not unlocked the new one
    const third = vi.fn(async () => "again");
    await act(async () => void hook!.press("other", null, "Saving", third));
    expect(third).not.toHaveBeenCalled();

    await act(async () => second.give("Stop request recorded."));
    expect(host.textContent).toBe("Stop request recorded.");
    expect(after).toHaveBeenCalledTimes(1);
  });
});

const settle = () => act(async () => new Promise((done) => setTimeout(done, 90)));
const button = (name: RegExp) => [...host.querySelectorAll("button")].find((b) => name.test(b.textContent ?? ""));

describe("what a dropped reply or a switched account leaves on a page", () => {
  beforeEach(() => {
    window.localStorage.clear();
    window.localStorage.setItem("apiKey", "aah_admin_key_1");
    for (const mock of [...Object.values(server), saved.saveBlob]) mock.mockReset();
    server.me.mockResolvedValue({ role: "admin", account: "Alpha Outfitters", slug: "alpha" });
    server.mailSchedule.mockResolvedValue({ available: true, mail_set: true, schedule: null, last_sent: null });
    window.scrollBy = vi.fn() as unknown as typeof window.scrollBy;
    Element.prototype.scrollIntoView = () => undefined;
  });

  it("does not save one account's deck onto the next account's page", async () => {
    let give: (file: Blob) => void = () => undefined;
    server.downloadDeck.mockImplementation(() => new Promise<Blob>((resolve) => (give = resolve)));
    await act(async () => root.render(<MonthlyEmail apiKey="aah_admin_key_1" writer />));
    await settle();
    await act(async () => button(/^Download the deck for /)!.click());
    await act(async () => root.render(<MonthlyEmail apiKey="aah_admin_key_2" writer />));
    await settle();
    await act(async () => give(new Blob(["alpha"])));
    await settle();
    expect(saved.saveBlob).not.toHaveBeenCalled();
    expect(host.textContent).not.toContain("is downloaded.");
    expect(button(/^Download the deck for /)?.getAttribute("aria-disabled"), "the next account's button stayed busy").toBeNull();
  });

  const row = { id: "r1", document_name: "Lease.pdf", signer_name: "Pat Lee", signer_email: "pat@example.com", status: "pending", created_at: "2027-01-01T00:00:00Z", expires_at: "2027-02-01T00:00:00Z" };

  async function withdraw(after: string) {
    server.signing.mockResolvedValue({ requests: [row] });
    await act(async () => root.render(<SigningPanel />));
    await settle();
    server.withdrawSigning.mockRejectedValue(new TypeError("fetch failed"));
    server.signing.mockResolvedValue({ requests: [{ ...row, status: after }] });
    await act(async () => button(/^Yes, withdraw it$/)!.click());
    await settle();
  }

  it("says a request is withdrawn when only the reply was lost", async () => {
    await withdraw("withdrawn");
    expect(host.textContent).toContain("The request for Pat Lee is withdrawn.");
    expect(host.textContent).not.toContain("Could not reach the server");
  });

  it("says a request is still waiting when nothing happened", async () => {
    await withdraw("pending");
    expect(host.textContent).toContain("No answer came back, and the request is still waiting. Try again.");
  });

  it("counts on the dashboard the posts of the past week that did not go out", async () => {
    const now = new Date().toISOString();
    const old = new Date(Date.now() - 30 * 86_400_000).toISOString();
    const post = (state: string, publish_at: string) => ({ state, publish_at });
    server.social.mockResolvedValue({ accounts: [], posts: [post("failed", now), post("failed", now), post("unknown", now), post("failed", old), post("published", now), { ...post("failed", now), posted_again: true }] });
    await act(async () => root.render(<PostsFailed apiKey="aah_admin_key_1" />));
    await settle();
    expect(host.textContent).toContain("2 posts did not go out and 1 post may not have gone out in the past week. Open Publish");
  });
});
