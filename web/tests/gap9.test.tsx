// @vitest-environment jsdom
/** The gaps the ninth review round found on Publish, Texting, Signing, Operations and the Access page. The server is a stand-in. */
import { readFileSync } from "node:fs";
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AccessPanel } from "@/components/AccessPanel";
import { FocusKeeper } from "@/components/FocusKeeper";
import { OperationsPanel } from "@/components/operations/OperationsPanel";
import { PlatformSection } from "@/components/PlatformSection";
import { PublishPanel } from "@/components/PublishPanel";
import { SigningPanel } from "@/components/SigningPanel";
import { TextingPanel } from "@/components/TextingPanel";
import { ApiError, api } from "@/lib/api";

const calls = vi.hoisted(() => ({
  me: vi.fn(), social: vi.fn(), queuePost: vi.fn(), changePost: vi.fn(), cancelPost: vi.fn(),
  texting: vi.fn(), sendText: vi.fn(), recordOptIn: vi.fn(), removeOptIn: vi.fn(), removeStop: vi.fn(), changeCampaign: vi.fn(), countSegments: vi.fn(),
  signing: vi.fn(), signingDocument: vi.fn(), withdrawSigning: vi.fn(), certificate: vi.fn(),
  access: vi.fn(), createKey: vi.fn(), saveCommentRules: vi.fn(), tools: vi.fn(), shipments: vi.fn(), receipts: vi.fn(), ads: vi.fn(), comments: vi.fn(), disputes: vi.fn(), addShipment: vi.fn(), platforms: vi.fn(), replaceCredentials: vi.fn(),
}));
const saved = vi.hoisted(() => [] as string[]);
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...calls } };
});
vi.mock("@/lib/report/download", () => ({ saveText: (_: string, name: string) => saved.push(name), saveBlob: (_: Blob, name: string) => saved.push(name), saveFile: () => undefined }));
vi.mock("next/link", () => ({ default: (props: React.AnchorHTMLAttributes<HTMLAnchorElement>) => <a {...props} /> }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;

const post = (over: Record<string, unknown>) => ({
  id: "p1", account_id: "a1", text: "Open late on Friday", title: "The shop front", image_url: "https://cdn.example.com/front.jpg", link: "https://example.com/friday",
  publish_at: "2027-03-01T10:00:00+00:00", state: "queued", result: "", url: null, detail: "", network: "bluesky", account: "alpha.bsky.social", ...over,
});
const ACCOUNTS = [
  { id: "a1", network: "bluesky", account: "alpha.bsky.social", connected: true },
  { id: "a2", network: "pinterest", account: "board", connected: true },
];
const SOCIAL = { can_connect: true, networks: { bluesky: [] }, accounts: ACCOUNTS, posts: [post({})], older: false };
const CAMPAIGN = { campaign_id: "order-updates", brand_id: "acme", use_case: "order updates", marketing: false, status: "approved", opt_out_reply: "No more texts.", help_reply: "Call 555-0100." };
const TEXTING = {
  can_send: true,
  brands: [{ brand_id: "acme", type: "standard", status: "verified", tax_id: "12-3" }],
  campaigns: [CAMPAIGN, { ...CAMPAIGN, campaign_id: "weekly-offers" }],
  numbers: [{ number: "+15550000001", campaign_id: "order-updates" }],
  opt_ins: 1,
  opt_outs: 0,
  consents: [{ recipient: "+15550000009", campaign_id: "order-updates", time_zone: null, agreed_at: "2026-12-01T10:00:00+00:00", stopped_at: null, stopped_by: null }],
  messages: [],
  inbound: [],
  older_texts: false,
  older_replies: false,
};
const REQUEST = { id: "r1", document_name: "Retainer.txt", signer_name: "Ana Reyes", signer_email: "ana@example.com", status: "pending", created_at: "2026-12-30T01:00:00Z", expires_at: "2027-01-02T01:00:00Z", client_link: null };

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  saved.length = 0;
  for (const mock of Object.values(calls)) mock.mockReset();
  calls.me.mockResolvedValue({ role: "admin", account: "Alpha Outfitters", slug: "alpha", downloads: true });
  calls.social.mockResolvedValue(SOCIAL);
  calls.texting.mockResolvedValue(TEXTING);
  calls.countSegments.mockResolvedValue({ segments: 1, encoding: "gsm7" });
  calls.signing.mockResolvedValue({ requests: [REQUEST, { ...REQUEST, id: "r2", signer_name: "Ben Cruz", status: "signed", signed_at: "2026-12-30T02:00:00Z" }] });
  calls.tools.mockResolvedValue({ tools: [] });
  calls.shipments.mockResolvedValue({ shipments: [] });
  calls.receipts.mockResolvedValue({ receipts: [], skipped: [] });
  calls.ads.mockResolvedValue({ plan: null, daily: false, writes: [] });
  calls.comments.mockResolvedValue({ rules: {}, auto: false, done: [], queue: [] });
  calls.disputes.mockResolvedValue({ queue: [], others: [], stats: { total: 0, win_rate_pct: null, at_stake: {} }, evidence: {}, stores: [] });
  calls.platforms.mockResolvedValue({ platforms: [{ platform: "ga4", label: "Google Analytics 4", metrics: [], fields: [{ key: "property_id", label: "GA4 property id", secret: true, hint: "", optional: false }] }] });
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  document.getElementById("announcer")?.remove();
});

const settle = async () => act(async () => new Promise((done) => setTimeout(done, 90)));
const mount = async (node: React.ReactNode) => {
  await act(async () =>
    root.render(
      <>
        <FocusKeeper />
        {node}
      </>,
    ),
  );
  await settle();
};
const nameOf = (el: Element) => el.getAttribute("aria-label") ?? el.textContent?.trim() ?? "";
const controls = () => [...host.querySelectorAll<HTMLElement>("button, summary")];
const named = (name: string | RegExp) => controls().find((c) => (typeof name === "string" ? nameOf(c) === name : name.test(nameOf(c))));
const press = async (name: string | RegExp) => {
  const control = named(name);
  expect(control, String(name)).toBeDefined();
  await act(async () => {
    control!.focus();
    control!.click();
  });
  await settle();
};
const form = (label: string | RegExp) => [...host.querySelectorAll("form")].find((f) => (typeof label === "string" ? f.getAttribute("aria-label") === label : label.test(f.getAttribute("aria-label") ?? "")))!;
const box = (within: ParentNode, name: string) => within.querySelector<HTMLInputElement>(`[name="${name}"]`) as HTMLInputElement;
const send = async (of: HTMLFormElement, values: Record<string, string> = {}) => {
  for (const [name, value] of Object.entries(values)) box(of, name).value = value;
  // as a person sends it: with the keyboard somewhere in the form
  await act(async () => {
    of.querySelector<HTMLElement>("input, textarea")?.focus();
    of.requestSubmit();
  });
  await settle();
};
const text = () => host.textContent ?? "";
/** A reply the test lets through when it likes. */
function held<T>(mock: ReturnType<typeof vi.fn>): (value: T) => Promise<void> {
  let release: (value: T) => void = () => undefined;
  mock.mockImplementation(() => new Promise<T>((resolve) => (release = resolve)));
  return async (value: T) => {
    await act(async () => release(value));
    await settle();
  };
}
const startsWithItsWords = () => {
  for (const control of host.querySelectorAll("button[aria-label], summary[aria-label]")) {
    const written = (control.textContent ?? "").trim();
    if (written) expect(control.getAttribute("aria-label")!.toLowerCase(), `"${written}"`).toMatch(new RegExp(`^${written.toLowerCase().replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}`));
  }
};

describe("publish", () => {
  it("lists what waits apart from what is over, and reaches the older posts", async () => {
    calls.social.mockResolvedValue({ ...SOCIAL, posts: [post({}), post({ id: "p0", state: "published", text: "Last week" })], older: true });
    await mount(<PublishPanel />);
    expect(host.querySelector('[aria-label="Waiting posts"]')!.textContent).toContain("Open late on Friday");
    expect(host.querySelector('[aria-label="Earlier posts"]')!.textContent).toContain("Last week");
    await press("Show older posts");
    expect(calls.social).toHaveBeenLastCalledWith(100);
  });

  it("asks before a post is cancelled, and answers where the post was", async () => {
    calls.social.mockResolvedValue({ ...SOCIAL, posts: [post({}), post({ id: "p2", text: "Second" })] });
    calls.cancelPost.mockImplementation(async () => {
      calls.social.mockResolvedValue({ ...SOCIAL, posts: [post({ id: "p2", text: "Second" }), post({ state: "cancelled" })] });
      return { state: "cancelled" };
    });
    await mount(<PublishPanel />);
    expect(named(/^Cancel: Open late on Friday/)?.tagName).toBe("SUMMARY");
    await press(/^Cancel: Open late/);
    expect(calls.cancelPost).not.toHaveBeenCalled();
    await press(/^Yes, cancel it: Open late/);
    expect(calls.cancelPost).toHaveBeenCalledWith("p1", expect.anything());
    await settle(); // the focus keeper waits a moment after the page stops changing
    const rows = [...host.querySelectorAll('[aria-label="Waiting posts"] > li')];
    expect(rows[0].textContent).toBe("The post is cancelled.");
    expect(rows[0].contains(document.activeElement)).toBe(true);
  });

  it("shows all that will go out, and saves a change to a waiting post", async () => {
    calls.changePost.mockResolvedValue({ id: "p1" });
    await mount(<PublishPanel />);
    const row = host.querySelector('[aria-label="Waiting posts"] > li')!;
    for (const words of ["Open late on Friday", "Image description: The shop front", "https://cdn.example.com/front.jpg", "https://example.com/friday"]) expect(row.textContent).toContain(words);
    const edit = form(/^Edit: /);
    expect(box(edit, "image").value).toBe("https://cdn.example.com/front.jpg");
    await send(edit, { text: "Open late on Saturday" });
    expect(calls.changePost).toHaveBeenCalledWith("p1", {
      account_id: "a1", text: "Open late on Saturday", title: "The shop front", image_url: "https://cdn.example.com/front.jpg", link: "https://example.com/friday", publish_at: "2027-03-01T10:00:00+00:00",
      seen: { account_id: "a1", text: "Open late on Friday", title: "The shop front", image_url: "https://cdn.example.com/front.jpg", link: "https://example.com/friday", publish_at: "2027-03-01T10:00:00+00:00" },
    });
    expect(row.textContent).toContain("The post is saved.");
    // the boxes keep the saved words, so that a second save does not put the old ones back
    expect(box(edit, "text").value).toBe("Open late on Saturday");
    await send(edit);
    expect(calls.changePost.mock.lastCall?.[1]).toMatchObject({ text: "Open late on Saturday", seen: { text: "Open late on Saturday" } });
  });

  it("says a press on another row was not taken while a post is being queued", async () => {
    const release = held(calls.queuePost);
    await mount(<PublishPanel />);
    await send(form("Write a post"), { text: "First" });
    await press(/^Yes, cancel it: /);
    const row = host.querySelector('[aria-label="Waiting posts"] > li')!;
    expect(row.textContent).toContain("That press was not taken");
    expect(calls.cancelPost).not.toHaveBeenCalled();
    await release({ id: "p9" });
  });

  it("says how large a picture may be", async () => {
    await mount(<PublishPanel />);
    expect(form("Write a post").textContent).toContain("Image address, up to 1 MB for Bluesky");
  });

  it("offers a failed post to be corrected and posted again", async () => {
    calls.social.mockResolvedValue({ ...SOCIAL, posts: [post({ state: "failed", detail: "the image address did not answer", publish_at: "2026-01-05T10:00:00+00:00" })] });
    calls.queuePost.mockResolvedValue({ id: "p9" });
    await mount(<PublishPanel />);
    const again = form(/^Correct and post again: /);
    await send(again, { image: "https://cdn.example.com/other.jpg" });
    expect(calls.queuePost).toHaveBeenCalledWith({ account_id: "a1", text: "Open late on Friday", title: "The shop front", image_url: "https://cdn.example.com/other.jpg", link: "https://example.com/friday", replaces: "p1", key: expect.stringMatching(/^web-/) });
  });

  it("does not offer an account that cannot post", async () => {
    calls.social.mockResolvedValue({ ...SOCIAL, accounts: [{ ...ACCOUNTS[0], connected: false }, ACCOUNTS[1]] });
    await mount(<PublishPanel />);
    expect([...box(form("Write a post"), "account").querySelectorAll("option")].map((o) => o.textContent)).toEqual(["Pinterest: board"]);
    expect(host.querySelector('[aria-label="Accounts"]')!.textContent).toContain("Not connected. Connect it again below to post to it.");
    expect(text()).toContain("so this post will fail");
  });

  it("after a save from an old screen, shows what someone else changed and keeps what was typed", async () => {
    calls.changePost.mockImplementationOnce(async () => {
      calls.social.mockResolvedValue({ ...SOCIAL, posts: [post({ link: "https://example.com/monday" })] });
      throw new ApiError(409, "The post was changed since you saw it. Check it and save again.");
    });
    await mount(<PublishPanel />);
    const edit = form(/^Edit: /);
    await send(edit, { text: "Open late on Saturday" });
    expect(text()).toContain("was changed since you saw it");
    expect([box(edit, "text").value, box(edit, "link").value]).toEqual(["Open late on Saturday", "https://example.com/monday"]);
  });

  it("keeps the account chosen for the next post, and says where each went", async () => {
    calls.queuePost.mockResolvedValue({ id: "p9" });
    await mount(<PublishPanel />);
    await send(form("Write a post"), { account: "a2", text: "A pin", image: "https://cdn.example.com/a.png" });
    expect(box(form("Write a post"), "account").value).toBe("a2");
    expect(box(form("Write a post"), "text").value).toBe("");
    expect(text()).toContain("The post is on its way to Pinterest: board.");
  });

  it("keeps what was typed while the post before was on its way, and says the second press was not taken", async () => {
    const release = held(calls.queuePost);
    await mount(<PublishPanel />);
    const write = form("Write a post");
    await send(write, { text: "First" });
    await send(write, { text: "Second" });
    expect(text()).toContain("That press was not taken");
    await release({ id: "p9" });
    expect(calls.queuePost).toHaveBeenCalledTimes(1);
    expect(box(write, "text").value).toBe("Second");
    expect(text()).toContain("That press was not taken");
  });

  it("says nothing more about a double press", async () => {
    const release = held(calls.queuePost);
    await mount(<PublishPanel />);
    const write = form("Write a post");
    await send(write, { text: "First" });
    await send(write);
    await release({ id: "p9" });
    expect(calls.queuePost).toHaveBeenCalledTimes(1);
    expect(text()).not.toContain("That press was not taken");
  });

  it("marks the text box when there is nothing to post", async () => {
    calls.queuePost.mockRejectedValue(new ApiError(422, "Write something or give an image."));
    await mount(<PublishPanel />);
    await send(form("Write a post"));
    expect(box(form("Write a post"), "text").getAttribute("aria-invalid")).toBe("true");
    expect(box(form("Write a post"), "image").getAttribute("aria-invalid")).toBeNull();
  });
});

describe("texting", () => {
  it("lets a number be written the way people write it", async () => {
    await mount(<TextingPanel />);
    for (const boxed of host.querySelectorAll<HTMLInputElement>('input[type="tel"], input[type="search"]')) expect(boxed.getAttribute("maxlength"), boxed.name).toBeNull();
    expect(host.querySelectorAll('input[type="tel"]')).toHaveLength(5);
  });

  it("reaches the texts and replies older than the newest", async () => {
    calls.texting.mockResolvedValue({ ...TEXTING, older_texts: true, older_replies: true, inbound: [{ from_number: "+15550000009", to_number: "+15550000001", body: "ok", received_at: "2026-12-30T01:00:00Z" }] });
    await mount(<TextingPanel />);
    await press("Show older texts");
    expect(calls.texting).toHaveBeenLastCalledWith(undefined, 100, 20);
    await press("Show older replies");
    expect(calls.texting).toHaveBeenLastCalledWith(undefined, 100, 40);
  });

  it("says what to register first in place of forms with empty lists", async () => {
    calls.texting.mockResolvedValue({ ...TEXTING, brands: [], campaigns: [], numbers: [], consents: [] });
    await mount(<TextingPanel />);
    expect(host.querySelectorAll("select")).toHaveLength(1);
    expect(box(form("Add a brand"), "type").tagName).toBe("SELECT");
    for (const label of ["Record an agreement", "Add a campaign", "Link a number"]) expect(form(label), label).toBeUndefined();
    expect(named("Send")).toBeUndefined();
    for (const words of ["Link a sending number first", "Add a campaign first", "Add a brand first"]) expect(text()).toContain(words);
  });

  it("puts the segment count after Send, so the button does not move as it is pressed", async () => {
    await mount(<TextingPanel />);
    const words = box(host, "text");
    words.value = "hello";
    await act(async () => {
      words.focus();
      words.blur();
    });
    await settle();
    const count = document.getElementById("sms-count")!;
    expect(named("Send")!.compareDocumentPosition(count) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(count.classList.contains("under")).toBe(true);
    expect(readFileSync("app/globals.css", "utf-8")).toMatch(/\.signing-form > \.under \{[^}]*flex-basis: 100%/);
  });

  it("answers where the removed agreement was", async () => {
    calls.texting.mockResolvedValue({ ...TEXTING, consents: [TEXTING.consents[0], { ...TEXTING.consents[0], recipient: "+15550000010" }] });
    calls.removeOptIn.mockImplementation(async () => {
      calls.texting.mockResolvedValue({ ...TEXTING, consents: [{ ...TEXTING.consents[0], recipient: "+15550000010" }] });
      return { recipient: "+15550000009" };
    });
    await mount(<TextingPanel />);
    await press("Remove agreement of +15550000009 to order-updates");
    await press(/^Yes, remove it: /);
    await settle();
    const rows = [...host.querySelectorAll('[aria-label="Who agreed and who stopped"] > li')];
    expect(rows[0].textContent).toBe("The agreement of +15550000009 is removed.");
    expect(rows[0].contains(document.activeElement)).toBe(true);
  });

  it("names every button by the words on it first", async () => {
    calls.texting.mockResolvedValue({ ...TEXTING, brands: [{ ...TEXTING.brands[0], status: "pending" }] });
    await mount(<TextingPanel />);
    expect(named("Record as verified: acme")).toBeDefined();
    startsWithItsWords();
  });

  it("says a press on a listed number was not taken while a text is on its way, even a second button of the same row", async () => {
    const release = held(calls.sendText);
    await mount(<TextingPanel />);
    await send(box(host, "text").form!, { to: "+15550000009", text: "order 2001 is ready" });
    await press(/^Yes, remove it: /);
    expect(host.querySelector('[aria-label="Who agreed and who stopped"] > li')!.textContent).toContain("That press was not taken");
    await release({ state: "queued", segments: 1 });

    calls.texting.mockResolvedValue({ ...TEXTING, consents: [{ ...TEXTING.consents[0], stopped_at: "2026-12-02T10:00:00+00:00", stopped_by: "staff" }] });
    act(() => root.unmount());
    root = createRoot(host);
    const undone = held(calls.removeStop);
    await mount(<TextingPanel />);
    await press(/^Yes, undo it: /);
    await press(/^Yes, remove it: /);
    expect(calls.removeOptIn).not.toHaveBeenCalled();
    expect(text()).toContain("That press was not taken");
    await undone({ recipient: "+15550000009" });
  });

  it("keeps the campaign chosen for the next agreement, and says which it was filed under", async () => {
    calls.recordOptIn.mockResolvedValue({ recipient: "+15550000011" });
    await mount(<TextingPanel />);
    const agree = form("Record an agreement");
    await send(agree, { campaign: "weekly-offers", recipient: "+15550000011" });
    expect(box(agree, "campaign").value).toBe("weekly-offers");
    expect(box(agree, "recipient").value).toBe("");
    expect(text()).toContain("+15550000011 is recorded on weekly-offers.");
  });

  it("keeps a second text typed while the first was on its way, and says it was not sent", async () => {
    const release = held(calls.sendText);
    await mount(<TextingPanel />);
    const sending = box(host, "text").form!;
    await send(sending, { to: "+15550000009", text: "order 2001 is ready" });
    await send(sending, { to: "+15550000010", text: "order 2002 is ready" });
    await release({ state: "queued", segments: 1 });
    expect(calls.sendText).toHaveBeenCalledTimes(1);
    expect([box(sending, "to").value, box(sending, "text").value]).toEqual(["+15550000010", "order 2002 is ready"]);
    expect(text()).toContain("That press was not taken");
  });

  it("sends what a campaign form was drawn from, and after a refusal shows what someone else changed", async () => {
    calls.changeCampaign.mockImplementationOnce(async () => {
      calls.texting.mockResolvedValue({ ...TEXTING, campaigns: [{ ...CAMPAIGN, opt_out_reply: "Stopped." }] });
      throw new ApiError(409, "Campaign order-updates was changed since you saw it. Check it and save again.");
    });
    calls.changeCampaign.mockResolvedValue({ status: "approved" });
    await mount(<TextingPanel />);
    const edit = form("Edit campaign order-updates");
    const drawn = { use_case: "order updates", marketing: false, opt_out_reply: "No more texts.", help_reply: "Call 555-0100." };
    await send(edit, { help: "Call 555-0111." });
    expect(calls.changeCampaign).toHaveBeenLastCalledWith("order-updates", { ...drawn, help_reply: "Call 555-0111.", seen: drawn });
    expect(text()).toContain("was changed since you saw it");
    expect([box(edit, "stop").value, box(edit, "help").value]).toEqual(["Stopped.", "Call 555-0111."]);
    await send(edit);
    expect(calls.changeCampaign).toHaveBeenLastCalledWith("order-updates", { ...drawn, opt_out_reply: "Stopped.", help_reply: "Call 555-0111.", seen: { ...drawn, opt_out_reply: "Stopped." } });
  });
});

describe("signing", () => {
  it("names the signer in every button of a row", async () => {
    await mount(<SigningPanel />);
    for (const name of ["Withdraw request for Retainer.txt (1 of 2), sent to Ana Reyes", "Yes, withdraw it: Retainer.txt (1 of 2), sent to Ana Reyes", "Download certificate for Retainer.txt (2 of 2), sent to Ben Cruz"]) expect(named(name), name).toBeDefined();
  });

  it("says a refused withdrawal and a failed download on the row that was pressed", async () => {
    calls.withdrawSigning.mockRejectedValue(new ApiError(409, "the signer already declined this request"));
    calls.signingDocument.mockRejectedValue(new TypeError("offline"));
    await mount(<SigningPanel />);
    await press(/^Yes, withdraw it/);
    const rows = [...host.querySelectorAll(".signing-list > li")];
    expect(rows[0].querySelector('[role="alert"]')?.textContent).toBe("The signer already declined this request.");
    expect(host.querySelectorAll('[role="alert"]')).toHaveLength(1);
    await press("Download document Retainer.txt (2 of 2), sent to Ben Cruz");
    expect(rows[1].querySelector('[role="alert"]')?.textContent).toContain("Could not reach the server");
  });

  it("says it is withdrawing while it withdraws", async () => {
    const release = held(calls.withdrawSigning);
    await mount(<SigningPanel />);
    await press(/^Yes, withdraw it/);
    expect(host.querySelector(".waiting")?.textContent).toContain("Withdrawing the request");
    expect(text()).not.toContain("Making the request");
    await release({ status: "withdrawn" });
    expect(text()).toContain("The request for Ana Reyes is withdrawn.");
  });

  it("saves a certificate under the name the server gave it", async () => {
    calls.certificate.mockResolvedValue({ text: "CERTIFICATE", name: "certificate-Retainer-Ben-Cruz.txt" });
    await mount(<SigningPanel />);
    await press(/^Download certificate/);
    expect(saved).toEqual(["certificate-Retainer-Ben-Cruz.txt"]);
  });

  it("reads that name from the download", async () => {
    const real = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
    const answered = vi.fn(async () => new Response("CERTIFICATE", { headers: { "content-disposition": "attachment; filename=\"certificate-Jos_.txt\"; filename*=UTF-8''certificate-Jos%C3%A9.txt" } }));
    vi.stubGlobal("fetch", answered);
    try {
      expect(await real.api.certificate("r2")).toEqual({ text: "CERTIFICATE", name: "certificate-José.txt" });
      answered.mockImplementation(async () => new Response("CERTIFICATE"));
      expect((await real.api.certificate("r2")).name).toBe("certificate-r2.txt");
    } finally {
      vi.unstubAllGlobals();
    }
    expect(api.certificate).toBe(calls.certificate);
  });
});

describe("operations", () => {
  const shipment = { order_id: "#2001", tracking_number: "RR2", status: "tracking", tracking_status: null, note: null, task_status: null, task_id: null, customer_told: false, told_number: null, needs: null, delivered_at: null, updated_at: "2026-12-30T10:00:00Z" };

  it("leaves a keyboard room under the pinned answer", () => {
    expect(readFileSync("app/globals.css", "utf-8")).toMatch(/html:has\(\.said\):not\(:has\(\.said :focus\)\) \{ scroll-padding-bottom: \d+px/);
  });

  it("finds an order that is no longer listed", async () => {
    calls.shipments.mockResolvedValue({ shipments: [shipment], older: true });
    await mount(createElement(OperationsPanel));
    expect(text()).toContain("Older delivered orders are not listed");
    await send(form("Find an order"), { find: "#900" });
    expect(calls.shipments).toHaveBeenLastCalledWith("#900");
  });

  it("says once that it is loading, and offers one Try again when nothing could be read", async () => {
    const release = held<{ shipments: [] }>(calls.shipments);
    await mount(createElement(OperationsPanel));
    expect(host.querySelector(".waiting")?.textContent).toContain("Loading");
    await release({ shipments: [] });
    expect(host.querySelector(".waiting")).toBeNull();

    act(() => root.unmount());
    root = createRoot(host);
    const reads = [calls.tools, calls.shipments, calls.receipts, calls.ads, calls.comments, calls.disputes];
    for (const read of reads) read.mockReset().mockRejectedValue(new TypeError("offline"));
    await mount(createElement(OperationsPanel));
    expect(host.querySelectorAll('[role="alert"]')).toHaveLength(1);
    calls.tools.mockResolvedValue({ tools: [] });
    calls.shipments.mockResolvedValue({ shipments: [] });
    calls.receipts.mockResolvedValue({ receipts: [], skipped: [] });
    calls.ads.mockResolvedValue({ plan: null, daily: false, writes: [] });
    calls.comments.mockResolvedValue({ rules: {}, auto: false, done: [], queue: [] });
    calls.disputes.mockResolvedValue({ queue: [], others: [], stats: { total: 0, win_rate_pct: null, at_stake: {} }, evidence: {}, stores: [] });
    await press("Try again");
    expect(host.querySelectorAll('[role="alert"]')).toHaveLength(0);
    expect(text()).toContain("No order is followed yet.");
  });

  it("keeps an order typed while the one before was being followed", async () => {
    const release = held(calls.addShipment);
    await mount(createElement(OperationsPanel));
    const follow = form("Follow an order");
    await send(follow, { order_id: "#1", tracking_number: "A1" });
    await send(follow, { order_id: "#2", tracking_number: "A2" });
    await release({ order_id: "#1", status: "tracking", note: null });
    expect(box(follow, "order_id").value).toBe("#2");
    expect(text()).toContain("That press was not taken");
  });

  it("names every button by the words on it first", async () => {
    calls.shipments.mockResolvedValue({ shipments: [shipment] });
    calls.receipts.mockResolvedValue({ receipts: [{ id: "c1", name: "courier.pdf", source: "upload", fields: { TOTAL: { amount: "4.00", confidence: 99 } }, problems: [], status: "needs_review", filed_path: null, filed_link: null, filing_problem: null, vendor: null, receipt_date: null, currency: null, readable: true, created_at: "2026-12-30T10:00:00Z" }], skipped: [] });
    calls.tools.mockResolvedValue({ tools: [{ tool: "track17", label: "17TRACK", does: "follows parcels", fields: [], connected: { account: "me" } }] });
    await mount(createElement(OperationsPanel));
    for (const name of ["I checked it, confirm courier.pdf", "Yes, remove it: courier.pdf", "Yes, remove it: order #2001", "Replace credentials of 17TRACK"]) expect(named(name), name).toBeDefined();
    startsWithItsWords();
  });
});

describe("comment rules", () => {
  it("are saved with what the boxes were drawn from, and show what someone else changed", async () => {
    const rules = { reply_rules: [], hide_keywords: ["spam"], review_keywords: [], hide_links: true };
    calls.comments.mockResolvedValue({ rules, auto: true, done: [], queue: [] });
    calls.saveCommentRules.mockImplementationOnce(async () => {
      calls.comments.mockResolvedValue({ rules, auto: false, done: [], queue: [] });
      throw new ApiError(409, "The comment rules were changed since you saw them. Check them and save again.");
    });
    await mount(createElement(OperationsPanel));
    const edit = form("Comment rules");
    await send(edit, { review_keywords: "refund" });
    expect(calls.saveCommentRules).toHaveBeenLastCalledWith({ ...rules, review_keywords: ["refund"] }, true, { rules, auto: true });
    expect([box(edit, "auto").checked, box(edit, "review_keywords").value]).toEqual([false, "refund"]);
  });
});

describe("a refused platform form", () => {
  const platform = [{ id: "c1", platform: "ga4", account: "123", name: null }];

  it("marks the empty box and answers beside the form that was pressed", async () => {
    await mount(<PlatformSection connections={platform} canKeep onChanged={async () => undefined} />);
    const update = host.querySelector<HTMLFormElement>("li form")!;
    await send(update);
    const empty = box(update, "field-property_id");
    expect(empty.getAttribute("aria-invalid")).toBe("true");
    expect(document.activeElement).toBe(empty);
    expect(update.closest("li")!.querySelector('[role="alert"]')?.textContent).toBe("Give GA4 property id.");
    expect(calls.replaceCredentials).not.toHaveBeenCalled();
  });
});

describe("the access page", () => {
  it("keeps a second key typed while the first was being made, and says it was not made", async () => {
    calls.access.mockResolvedValue({ keys: [], stores: [], clients_on: false, stores_on: false, portal_url: null, connections: [] });
    const release = held(calls.createKey);
    await mount(<AccessPanel />);
    const make = [...host.querySelectorAll("form")].find((f) => f.querySelector('[name="label"]'))!;
    await send(make, { label: "For Ana" });
    await send(make, { label: "For Ben" });
    await release({ key: "aah_viewer_key_2", label: "For Ana", role: "viewer" });
    expect(calls.createKey).toHaveBeenCalledTimes(1);
    expect(box(make, "label").value).toBe("For Ben");
    expect(text()).toContain("That press was not taken");
  });
});