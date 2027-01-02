// @vitest-environment jsdom
/**
 * What a person could not see or hear: an answer written far from the button, a box not marked, a panel drawn twice, a table that looks like the one under it,
 * and a press that said nothing. The server is a stand-in. jsdom lays nothing out, so what depends on the screen is read from the style sheet.
 */
import { readFileSync } from "node:fs";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import Dashboard from "@/app/page";
import { DeliveriesPanel } from "@/components/DeliveriesPanel";
import { OperationsPanel } from "@/components/operations/OperationsPanel";
import { PublishPanel } from "@/components/PublishPanel";
import { SearchPanel } from "@/components/SearchPanel";
import { TextingPanel } from "@/components/TextingPanel";
import { ApiError, errorText } from "@/lib/api";

const server = vi.hoisted(() => ({
  me: vi.fn(), kpis: vi.fn(), connections: vi.fn(), runs: vi.fn(), resumeSync: vi.fn(), searchQueries: vi.fn(), storeDeliveries: vi.fn(),
  texting: vi.fn(), addBrand: vi.fn(), ruleRegistration: vi.fn(), countSegments: vi.fn(), recordStop: vi.fn(), removeStop: vi.fn(), eraseRecipient: vi.fn(), removeOptIn: vi.fn(), changeBrand: vi.fn(), sendText: vi.fn(),
  social: vi.fn(), queuePost: vi.fn(),
  tools: vi.fn(), connectTool: vi.fn(), shipments: vi.fn(), receipts: vi.fn(), ads: vi.fn(), newAdPlan: vi.fn(), comments: vi.fn(), disputes: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...server } };
});
vi.mock("next/link", () => ({ default: (props: React.AnchorHTMLAttributes<HTMLAnchorElement>) => <a {...props} /> }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;

const row = (query: string) => ({ query, clicks: 3, impressions: 40, position: 2.5 });
const TEXTING = {
  can_send: true,
  brands: [{ brand_id: "acme", type: "standard", status: "pending", tax_id: "12-3" }],
  campaigns: [],
  numbers: [{ number: "+15550000001", campaign_id: "visits" }],
  opt_ins: 1,
  opt_outs: 1,
  consents: [{ recipient: "+15550000009", campaign_id: "visits", time_zone: null, agreed_at: "2026-12-01T10:00:00+00:00", stopped_at: "2026-12-02T10:00:00+00:00", stopped_by: "staff" }],
  messages: [{ key: "k1", from_number: "+15550000001", to_number: "+15550000009", body: "Hello", segments: 1, state: "dead", detail: "opted_out", created_at: "2026-12-02T10:00:00+00:00" }],
  inbound: [],
};
const SOCIAL = {
  accounts: [{ id: "a1", network: "bluesky", account: "alpha.bsky.social" }],
  posts: [{ id: "p1", text: "Open late", title: "", publish_at: "2026-12-30T10:00:00+00:00", state: "published", result: "at://did:plc:x/app.bsky.feed.post/1", url: "https://bsky.app/profile/did:plc:x/post/1", detail: "", network: "bluesky", account: "alpha.bsky.social" }],
  networks: {},
  can_connect: false,
};

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  for (const mock of Object.values(server)) mock.mockReset();
  server.me.mockResolvedValue({ role: "admin", account: "Alpha Outfitters", slug: "alpha" });
  server.kpis.mockImplementation(async (days: number) => ({ window_days: days, metrics: [], today: "2026-12-30", last_synced_at: null, points: [], earlier_points: [] }));
  server.connections.mockResolvedValue({ connections: [] });
  server.runs.mockResolvedValue({ runs: [] });
  server.searchQueries.mockImplementation(async (like?: string) => ({ days: 28, top: [row("wool cap")], like: like ? (like === "zzzz" ? [] : [row("wool cap")]) : null }));
  server.storeDeliveries.mockResolvedValue({ deliveries: [{ received_at: "2026-12-30T10:00:00+00:00", store: "s.myshopify.com", topic: "orders/create", order_id: "1", conversion: null, conversion_note: null }] });
  server.texting.mockResolvedValue(TEXTING);
  server.social.mockResolvedValue(SOCIAL);
  server.tools.mockResolvedValue({ tools: [{ tool: "track17", label: "17TRACK", does: "follows parcels", fields: [{ key: "key", label: "Security key", secret: true, hint: "", optional: false }], connected: null }] });
  server.shipments.mockResolvedValue({ shipments: [] });
  server.receipts.mockResolvedValue({ receipts: [] });
  server.ads.mockResolvedValue({ plan: null, daily: false, writes: [] });
  server.comments.mockResolvedValue({ rules: {}, auto: false, done: [], queue: [] });
  server.disputes.mockResolvedValue({ queue: [], stats: { total: 0, win_rate_pct: null, at_stake: {} }, evidence: {}, stores: [] });
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  document.getElementById("announcer")?.remove();
});

const settle = async () => act(async () => new Promise((done) => setTimeout(done, 80)));
const mount = async (node: React.ReactNode) => {
  await act(async () => root.render(node));
  await settle();
};
const named = (name: string) => [...host.querySelectorAll("button")].find((b) => (b.getAttribute("aria-label") ?? b.textContent?.trim()) === name);
const press = async (name: string) => {
  const button = named(name);
  expect(button, name).toBeDefined();
  await act(async () => {
    button?.focus();
    button?.click();
  });
  await settle();
};
const form = (label: string) => host.querySelector<HTMLFormElement>(`form[aria-label="${label}"]`) as HTMLFormElement;
const box = (within: Element, name: string) => within.querySelector<HTMLInputElement>(`[name="${name}"]`) as HTMLInputElement;
const described = (el: Element) => (el.getAttribute("aria-describedby") ?? "").split(" ").map((id) => document.getElementById(id)?.textContent ?? "").join("");
const said = () => document.getElementById("announcer")?.textContent ?? "";
const headings = () => [...host.querySelectorAll("h2")].map((h) => h.textContent);

describe("the dashboard", () => {
  it("draws Search queries and Store messages once, however often the range changes", async () => {
    await mount(<Dashboard />);
    for (const range of ["30 days", "7 days", "90 days"]) {
      const button = [...host.querySelectorAll("button")].find((b) => b.textContent?.includes(range));
      expect(button, range).toBeDefined();
      await act(async () => button?.click());
      await settle();
    }
    expect(headings().filter((h) => h === "Search queries")).toHaveLength(1);
    expect(headings().filter((h) => h === "Store messages")).toHaveLength(1);
  });
});

describe("the search panel", () => {
  const find = async (words: string) => {
    box(host, "like").value = words;
    await press("Find");
  };

  it("gives each table a heading, says what Find found, and keeps the button under the keyboard", async () => {
    await mount(<SearchPanel />);
    await find("wool");
    expect([...host.querySelectorAll("h3")].map((h) => h.textContent)).toEqual(["Queries like wool", "Most clicked"]);
    expect(said()).toContain("Queries like wool: 1.");
    expect(named("Find")?.disabled).toBe(false);
    expect(document.activeElement).toBe(named("Find"));
  });

  it("says that nothing is like words that match nothing", async () => {
    await mount(<SearchPanel />);
    await find("zzzz");
    expect(host.textContent).toContain("Nothing like that in your searches.");
    expect(said()).toContain("Nothing like zzzz.");
    expect(host.querySelectorAll("table")).toHaveLength(1);
  });

  it("lets a long query and the column names wrap, so the figures stay on a phone", async () => {
    await mount(<SearchPanel />);
    expect(host.querySelector("table")?.parentElement?.classList.contains("queries")).toBe(true);
    expect(readFileSync("app/globals.css", "utf-8")).toMatch(/\.table-wrap\.queries th \{[^}]*white-space: normal/);
  });
});

describe("Check again on store messages", () => {
  it("stays under the keyboard and says that it looked", async () => {
    await mount(<DeliveriesPanel />);
    await press("Check again");
    expect(named("Check again")?.disabled).toBe(false);
    expect(document.activeElement).toBe(named("Check again"));
    expect(host.textContent).toContain("Checked. Store messages listed: 1.");
    expect(said()).toContain("Checked. Store messages listed: 1.");
  });
});

describe("a resumed sync", () => {
  it("is still on screen as a sentence after the notice is gone, with the keyboard on it", async () => {
    const connection = (paused_reason: string | null) => ({ id: "c1", platform: "odoo", external_account: "books", display_name: "Books", status: "active", token_expires_at: null, paused_reason });
    server.connections.mockResolvedValue({ connections: [connection("it failed 8 times in a row")] });
    server.resumeSync.mockImplementation(async () => {
      server.connections.mockResolvedValue({ connections: [connection(null)] });
      return { id: "c1", resumed: true };
    });
    await mount(<Dashboard />);
    await press("Resume the sync of Books");
    const sentence = "Automatic sync of Books is on again.";
    expect(host.textContent).not.toContain("is paused");
    expect(document.activeElement?.textContent).toBe(sentence);
  });
});

describe("texting", () => {
  it("says a refusal under the form it is about, marks the box and puts the keyboard in it", async () => {
    server.addBrand.mockRejectedValue(new ApiError(422, "Brand short name: use up to 64 letters, digits, dots or hyphens, with no spaces.", ["brand_id"]));
    await mount(<TextingPanel />);
    await press("Add brand");
    const brand = box(form("Add a brand"), "brand");
    expect(brand.getAttribute("aria-invalid")).toBe("true");
    expect(described(brand)).toContain("Brand short name");
    expect(document.activeElement).toBe(brand);
    expect(form("Add a brand").nextElementSibling?.textContent).toContain("Brand short name");
    expect(host.querySelectorAll('[role="alert"]')).toHaveLength(1);
  });

  it("marks the agency key that is not this server's", async () => {
    server.ruleRegistration.mockRejectedValue(new ApiError(403, "That agency key is not this server's."));
    await mount(<TextingPanel />);
    await press("Record");
    const agency = box(host, "agency");
    expect(document.activeElement).toBe(agency);
    expect(described(agency)).toContain("That agency key is not this server's.");
  });

  it("reads out the number of segments and ties it to the text box", async () => {
    server.countSegments.mockResolvedValue({ segments: 3, encoding: "gsm7" });
    await mount(<TextingPanel />);
    const text = box(host, "text");
    text.value = "a long text";
    await act(async () => {
      text.focus();
      text.blur();
    });
    await settle();
    expect(described(text)).toBe("3 segments");
    expect(said()).toContain("This text is 3 segments.");
  });

  it("says states and reasons in words", async () => {
    await mount(<TextingPanel />);
    const texts = host.querySelector('[aria-label="Texts"]')?.textContent ?? "";
    expect(texts).toContain("not sent: they replied STOP");
    expect(texts).not.toContain("opted_out");
  });

  it("lists who agreed and who stopped, records a stop asked for by phone, and takes back one recorded by mistake", async () => {
    server.recordStop.mockResolvedValue({ recipient: "+15550000010" });
    server.removeStop.mockResolvedValue({ recipient: "+15550000009" });
    await mount(<TextingPanel />);
    const listed = () => host.querySelector('[aria-label="Who agreed and who stopped"]')?.textContent ?? "";
    expect(listed()).toContain("+15550000009");
    expect(listed()).toContain("recorded by your team");
    server.eraseRecipient.mockResolvedValue({ recipient: "+15550000011", texts: 1, replies: 2, agreements: 1 });
    box(form("Erase a person"), "recipient").value = "+15550000011";
    await press("Yes, erase them");
    expect(server.eraseRecipient).toHaveBeenCalledWith("+15550000011");
    expect(host.textContent).toContain("+15550000011 is erased: 1 text and 2 replies.");
    box(form("Record a request to stop"), "recipient").value = "+15550000010";
    await press("Record the request");
    expect(server.recordStop).toHaveBeenCalledWith("+15550000010");
    expect(host.textContent).toContain("+15550000010 will get no more texts.");
    await press("Yes, undo it: stop for +15550000009");
    expect(server.removeStop).toHaveBeenCalledWith("+15550000009");
    expect(box(host, "find")).not.toBeNull();
    box(host, "find").value = "0009";
    await press("Find");
    expect(server.texting).toHaveBeenLastCalledWith("0009");
  });

  it("offers an admin a way to change a registration", async () => {
    server.changeBrand.mockResolvedValue({ status: "pending" });
    await mount(<TextingPanel />);
    await press("Save brand");
    expect(server.changeBrand).toHaveBeenCalledWith("acme", { type: "standard", tax_id: "12-3", seen: { type: "standard", tax_id: "12-3" } });
    expect(host.textContent).toContain("Brand acme is saved and pending.");
  });

  it("tells a viewer why nothing can be sent, instead of an empty heading", async () => {
    server.me.mockResolvedValue({ role: "viewer", account: "Alpha Outfitters", slug: "alpha" });
    await mount(<TextingPanel />);
    expect(host.textContent).toContain("A viewer key can read this page.");
    expect(headings()).not.toContain("Send a text");
    expect(named("Record the request")).toBeUndefined();
    expect(named("Yes, undo it")).toBeUndefined();
  });

  it("says that nothing is registered instead of leaving the heading bare", async () => {
    server.me.mockResolvedValue({ role: "viewer", account: "Alpha Outfitters", slug: "alpha" });
    server.texting.mockResolvedValue({ ...TEXTING, brands: [], campaigns: [], numbers: [] });
    await mount(<TextingPanel />);
    expect(host.textContent).toContain("Nothing is registered yet.");
  });
});

describe("publishing", () => {
  it("says a refusal under the post form and marks the box", async () => {
    server.queuePost.mockRejectedValue(new ApiError(422, "That time has already passed."));
    await mount(<PublishPanel />);
    await press("Post");
    const at = box(form("Write a post"), "at");
    expect(described(at)).toBe("That time has already passed.");
    expect(document.activeElement).toBe(at);
    expect(form("Write a post").nextElementSibling?.textContent).toBe("That time has already passed.");
  });

  it("links a published post instead of printing its address", async () => {
    await mount(<PublishPanel />);
    const link = [...host.querySelectorAll("a")].find((a) => a.textContent === "View post");
    expect(link?.getAttribute("href")).toBe("https://bsky.app/profile/did:plc:x/post/1");
    expect(host.textContent).not.toContain("at://");
  });

  it("tells a viewer why nothing can be posted, instead of an empty heading", async () => {
    server.me.mockResolvedValue({ role: "viewer", account: "Alpha Outfitters", slug: "alpha" });
    await mount(<PublishPanel />);
    expect(host.textContent).toContain("A viewer key can read this page.");
    expect(headings()).not.toContain("Write a post");
  });

  it("says that no account is connected instead of leaving the heading bare", async () => {
    server.me.mockResolvedValue({ role: "viewer", account: "Alpha Outfitters", slug: "alpha" });
    server.social.mockResolvedValue({ ...SOCIAL, accounts: [], posts: [] });
    await mount(<PublishPanel />);
    expect(host.textContent).toContain("No account is connected yet.");
  });
});

describe("operations", () => {
  const press17 = async () => press("Save");

  it("keeps an answer on screen while its section is", async () => {
    await mount(<OperationsPanel />);
    await press17();
    expect(host.querySelector('[role="alert"]')?.parentElement?.className).toBe("said");
    expect(readFileSync("app/globals.css", "utf-8")).toMatch(/\.said \{[^}]*position: sticky; bottom: 0/);
  });

  it("marks the box left empty and puts the keyboard in it", async () => {
    await mount(<OperationsPanel />);
    await press17();
    const key = box(form("17TRACK"), "key");
    expect(document.activeElement).toBe(key);
    expect(described(key)).toBe("Give Security key.");
    expect(server.connectTool).not.toHaveBeenCalled();
  });

  it("marks the key a tool refused", async () => {
    server.connectTool.mockRejectedValue(new ApiError(422, "17TRACK did not accept that. Check what you typed and try again.", ["key"]));
    await mount(<OperationsPanel />);
    box(form("17TRACK"), "key").value = "wrong";
    await press17();
    expect(document.activeElement).toBe(box(form("17TRACK"), "key"));
    expect(described(box(form("17TRACK"), "key"))).toContain("did not accept");
  });

  it("marks the amount that is not an amount of money", async () => {
    await mount(<OperationsPanel />);
    const plan = form("Make an ad plan");
    box(plan, "dead_spend").value = "fifty";
    await press("Make a plan");
    expect(document.activeElement).toBe(box(plan, "dead_spend"));
    expect(box(plan, "min_spend").getAttribute("aria-invalid")).toBeNull();
  });
});

describe("a refusal for the key's role", () => {
  it("is said without the server's code words", () => {
    expect(errorText(new ApiError(403, "role viewer may not write:sync"), "x")).toBe("This key may not do that. Use a key with a higher role.");
  });
});

describe("what happens while nothing is being pressed, and names that tell two rows apart", () => {
  it("says that a text which was on its way was not delivered", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const sent = { ...TEXTING.messages[0], state: "sent", detail: "" };
      server.texting.mockResolvedValue({ ...TEXTING, messages: [sent] });
      await mount(<TextingPanel />);
      expect(said()).not.toContain("+15550000009");
      server.texting.mockResolvedValue({ ...TEXTING, messages: [{ ...sent, state: "undelivered" }] });
      await act(async () => vi.advanceTimersByTimeAsync(5100));
      await settle();
      expect(said()).toContain("The text to +15550000009 is");
    } finally {
      vi.useRealTimers();
    }
  });

  it("names the account on the buttons of a waiting post", async () => {
    server.social.mockResolvedValue({ ...SOCIAL, posts: [{ ...SOCIAL.posts[0], state: "queued", url: null, publish_at: "2027-03-05T01:00:00+00:00" }] });
    await mount(<PublishPanel />);
    const names = [...host.querySelectorAll("summary")].map((s) => s.getAttribute("aria-label") ?? "");
    expect(names.find((n) => n.startsWith("Edit: "))).toContain("Bluesky: alpha.bsky.social");
    expect(names.find((n) => n.startsWith("Cancel: "))).toContain("Bluesky: alpha.bsky.social");
  });

  it("says what Find an order found", async () => {
    server.shipments.mockResolvedValue({ shipments: [], older: true });
    await mount(<OperationsPanel />);
    const find = form("Find an order");
    box(find, "find").value = "nothing-like-this";
    await act(async () => find.querySelector("button")?.click());
    await settle();
    expect(said()).toBe("No order or tracking number like that.");
  });
});
