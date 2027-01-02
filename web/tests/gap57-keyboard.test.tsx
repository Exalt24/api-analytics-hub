// @vitest-environment jsdom
/** A press made while another is still on its way is answered: nothing a person pressed is dropped without a word. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MISSED } from "@/components/Answer";
import { MonthlyEmail } from "@/components/MonthlyEmail";
import { SearchPanel } from "@/components/SearchPanel";
import { SigningPanel } from "@/components/SigningPanel";
import { SyncButton } from "@/components/SyncButton";

const server = vi.hoisted(() => ({ me: vi.fn(), mailSchedule: vi.fn(), saveMailSchedule: vi.fn(), downloadDeck: vi.fn(), signing: vi.fn(), withdrawSigning: vi.fn(), searchQueries: vi.fn(), syncNow: vi.fn() }));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...server } };
});
vi.mock("next/link", () => ({ default: (props: React.AnchorHTMLAttributes<HTMLAnchorElement>) => <a {...props} /> }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  for (const mock of Object.values(server)) mock.mockReset();
  server.me.mockResolvedValue({ role: "admin", account: "Alpha Outfitters", slug: "alpha", downloads: true });
  window.scrollBy = vi.fn() as unknown as typeof window.scrollBy;
  Element.prototype.scrollIntoView = () => undefined;
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
  document.getElementById("announcer")?.remove();
});

const wait = () => act(async () => new Promise((done) => setTimeout(done, 30)));
const mount = async (node: React.ReactNode) => {
  await act(async () => root.render(node));
  await wait();
};
const never = () => new Promise<never>(() => undefined);
const labelled = (start: string) => [...host.querySelectorAll("button")].find((b) => (b.getAttribute("aria-label") ?? b.textContent ?? "").startsWith(start)) as HTMLButtonElement;
const press = async (start: string) => {
  await act(async () => labelled(start).click());
  await wait();
};
const send = async (form: Element) => {
  await act(async () => (form as HTMLFormElement).requestSubmit());
  await wait();
};

describe("a press made while another is on its way", () => {
  it("answers Save email pressed while a deck downloads", async () => {
    server.mailSchedule.mockResolvedValue({ available: true, mail_set: true, schedule: { email: "owner@example.test", day_of_month: 3, enabled: true }, last_sent: null, decks: [] });
    server.downloadDeck.mockImplementation(never);
    await mount(<MonthlyEmail apiKey="aah_admin_key_1" writer />);
    await press("Download the deck");
    await send(host.querySelector('input[name="email"]')!.closest("form")!);
    expect(server.saveMailSchedule).not.toHaveBeenCalled();
    expect(host.textContent).toContain(MISSED);
  });

  it("answers a second withdrawal, and not the same one pressed twice", async () => {
    const request = (id: string, signer_name: string) => ({ id, document_name: "Retainer.txt", signer_name, signer_email: "a@example.com", status: "pending", created_at: "2026-12-30T01:00:00Z", expires_at: "2099-01-02T01:00:00Z", client_link: null });
    server.signing.mockResolvedValue({ requests: [request("r1", "Ana Reyes"), request("r2", "Ben Cruz")] });
    server.withdrawSigning.mockImplementation(never);
    await mount(<SigningPanel />);
    await press("Yes, withdraw it: Retainer.txt (1 of 2)");
    await press("Yes, withdraw it: Retainer.txt (1 of 2)");
    expect(host.textContent).not.toContain(MISSED);
    await press("Yes, withdraw it: Retainer.txt (2 of 2)");
    expect(server.withdrawSigning).toHaveBeenCalledTimes(1);
    expect([...host.querySelectorAll(".signing-list > li")][1].textContent).toContain(MISSED);
  });

  it("answers a new signing request pressed while a withdrawal is on its way", async () => {
    server.signing.mockResolvedValue({ requests: [{ id: "r1", document_name: "Retainer.txt", signer_name: "Ana Reyes", signer_email: "a@example.com", status: "pending", created_at: "2026-12-30T01:00:00Z", expires_at: "2099-01-02T01:00:00Z", client_link: null }] });
    server.withdrawSigning.mockImplementation(never);
    await mount(<SigningPanel />);
    await press("Yes, withdraw it");
    await send(host.querySelector('input[name="email"]')!.closest("form")!);
    expect(host.textContent).toContain(MISSED);
  });

  it("answers Sync now for another period while a sync runs, and not the same one", async () => {
    server.syncNow.mockImplementation(never);
    const targets = [{ id: "c1", name: "north.example" }];
    await mount(<SyncButton targets={targets} days={30} onFinished={() => undefined} />);
    await press("Sync now");
    await press("Syncing");
    expect(host.textContent).not.toContain(MISSED);
    await mount(<SyncButton targets={targets} days={90} onFinished={() => undefined} />);
    await press("Syncing");
    expect(server.syncNow).toHaveBeenCalledTimes(1);
    expect(host.textContent).toContain(MISSED);
  });

  it("answers a search for other words while one is being looked for", async () => {
    const answer = { days: 28, since: null, top: [{ query: "socks", clicks: 3, impressions: 9, position: 2 }], like: null };
    server.searchQueries.mockResolvedValueOnce(answer).mockImplementation(never);
    await mount(<SearchPanel />);
    const box = host.querySelector<HTMLInputElement>('input[name="like"]')!;
    box.value = "wool";
    await send(box.closest("form")!);
    await send(box.closest("form")!);
    expect(host.textContent).not.toContain(MISSED);
    box.value = "cotton";
    await send(box.closest("form")!);
    expect(server.searchQueries).toHaveBeenCalledTimes(2);
    expect(host.textContent).toContain(MISSED);
  });
});