// @vitest-environment jsdom
/** Things that changed under an open page, and things said twice or left over: each is read again, or cleared, before it can mislead. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ConfirmWords } from "@/components/ConfirmWords";
import { MonthlyEmail } from "@/components/MonthlyEmail";
import { PublishPanel } from "@/components/PublishPanel";
import { StockSetup } from "@/components/StockSetup";
import { useChange } from "@/components/operations/shared";
import { ApiError } from "@/lib/api";

const calls = vi.hoisted(() => ({
  me: vi.fn(), social: vi.fn(), changePost: vi.fn(), mailSchedule: vi.fn(), saveMailSchedule: vi.fn(), stockSetup: vi.fn(), saveSupplier: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...calls } };
});
vi.mock("next/link", () => ({ default: (props: React.AnchorHTMLAttributes<HTMLAnchorElement>) => <a {...props} /> }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  for (const mock of Object.values(calls)) mock.mockReset();
  calls.me.mockResolvedValue({ role: "admin", account: "Alpha Outfitters", slug: "alpha", downloads: true });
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

const mount = async (node: React.ReactNode) => {
  await act(async () => root.render(node));
  await act(async () => new Promise((done) => setTimeout(done, 20)));
};
const button = (name: string) => [...host.querySelectorAll("button")].find((b) => (b.getAttribute("aria-label") ?? b.textContent) === name) as HTMLButtonElement;
const press = async (name: string) => act(async () => button(name).click());
const submit = async (form: string) => {
  await act(async () => host.querySelector<HTMLFormElement>(form)?.requestSubmit());
  await act(async () => new Promise((done) => setTimeout(done, 20)));
};

describe("a press on something that is gone", () => {
  it("reads the list again, so the gone row does not stay with its buttons", async () => {
    const after = vi.fn(async () => undefined);
    let hook: ReturnType<typeof useChange>;
    function Section() {
      hook = useChange(after);
      return <p>{hook.error}</p>;
    }
    await mount(<Section />);
    await act(async () => void hook.run("Confirming", async () => { throw new ApiError(404, "That receipt was already removed."); }));
    expect(after).toHaveBeenCalledTimes(1);
    expect(host.textContent).toBe("That receipt was already removed.");
  });
});

describe("the monthly email's last answer", () => {
  it("does not stay beside the refusal of the next press", async () => {
    calls.mailSchedule.mockResolvedValue({ available: true, mail_set: true, schedule: null, last_sent: null });
    calls.saveMailSchedule.mockResolvedValue({ email: "owner@client.example", day_of_month: 3, enabled: false });
    await mount(<MonthlyEmail apiKey="aah_admin_key_1" writer />);
    const box = () => host.querySelector<HTMLInputElement>('input[name="email"]') as HTMLInputElement;
    const form = () => box().closest("form") as HTMLFormElement;
    box().value = "owner@client.example";
    await act(async () => form().requestSubmit());
    expect(host.textContent).toContain("Saved.");
    box().value = "owner@client,invalid";
    await act(async () => form().requestSubmit());
    expect(host.textContent).toContain("Type one email address.");
    expect(host.textContent).not.toContain("Saved.");
  });
});

describe("a supplier saved from a form filled by Change", () => {
  it("says which products the form showed on the supplier, so one moved since is not taken back", async () => {
    const sock = { id: "p1", product_title: "Crew Socks", variant_title: "", sku: "SOCK", supplier: "Acme Goods" };
    calls.stockSetup.mockResolvedValue({ suppliers: [{ name: "Acme Goods", lead_time_days: 9 }], products: [sock] });
    calls.saveSupplier.mockResolvedValue({ name: "Acme Goods", lead_time_days: 9, products: 1 });
    await mount(<StockSetup changed={() => undefined} />);
    await press("Change Acme Goods");
    await submit('form[aria-label="Add or change a supplier"]');
    expect(calls.saveSupplier).toHaveBeenCalledWith(expect.objectContaining({ seen_products: ["p1"], seen_lead_time_days: 9 }));
  });
});

describe("what a block warns of", () => {
  it("is read with that block's own buttons, never with another's, and a box's hint is not a warning", async () => {
    await mount(
      <>
        <ConfirmWords />
        <details className="ask">
          <summary>Suppliers</summary>
          <details className="ask">
            <summary>Remove</summary>
            <p>Its products stay.</p>
            <button type="button">Yes, remove it</button>
          </details>
          <button type="button">Change the other</button>
          <form>
            <div className="field-box">
              <input aria-describedby="h1" />
              <p id="h1">A long hint about this box.</p>
              <p>Open the approval page: the link appears once it is typed.</p>
            </div>
            <input aria-describedby="h2" />
            <p id="h2">A hint outside a box.</p>
            <button type="submit">Save supplier</button>
          </form>
        </details>
      </>,
    );
    for (const name of ["Yes, remove it", "Change the other", "Save supplier"]) await act(async () => button(name).focus());
    const said = (name: string) => (button(name).getAttribute("aria-describedby") ?? "").split(" ").filter(Boolean).map((id) => document.getElementById(id)?.textContent);
    expect(said("Yes, remove it")).toEqual(["Its products stay."]);
    expect(said("Change the other")).toEqual([]);
    expect(said("Save supplier")).toEqual([]);
  });
});

describe("a post saved after it was cancelled elsewhere", () => {
  it("is refused once, not twice over", async () => {
    const post = { id: "p1", account_id: "a1", text: "Open late", title: "", image_url: "", link: "", publish_at: "2099-01-01T09:00:00+00:00", state: "queued", result: "", url: null, detail: "", network: "bluesky", account: "alpha.bsky.social" };
    const social = (state: string) => ({ can_connect: true, networks: { bluesky: [] }, accounts: [{ id: "a1", network: "bluesky", account: "alpha.bsky.social", connected: true }], posts: [{ ...post, state }], older: false });
    // the later reads take a moment, as a real server does
    calls.social.mockResolvedValueOnce(social("queued")).mockImplementation(() => new Promise((done) => setTimeout(() => done(social("cancelled")), 5)));
    calls.changePost.mockRejectedValue(new ApiError(409, "Only a post that is still waiting can be changed."));
    await mount(<PublishPanel />);
    let said = 0;
    const watch = new MutationObserver((records) => {
      for (const record of records)
        for (const node of record.addedNodes)
          if (node instanceof Element) said += [node, ...node.querySelectorAll('[role="alert"]')].filter((n) => n.getAttribute("role") === "alert" && n.textContent === "Only a post that is still waiting can be changed.").length;
    });
    watch.observe(host, { childList: true, subtree: true });
    await act(async () => host.querySelector<HTMLFormElement>('form[aria-label^="Edit:"]')?.requestSubmit());
    for (let tick = 0; tick < 10; tick++) await act(async () => new Promise((done) => setTimeout(done, 10)));
    watch.disconnect();
    expect(said).toBe(1);
  });
});
