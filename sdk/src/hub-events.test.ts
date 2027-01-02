import assert from "node:assert/strict";
import { readFileSync, writeFileSync } from "node:fs";
import { stripTypeScriptTypes } from "node:module";
import { test } from "node:test";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { createClient, init, looksPersonal, readTouch } from "./hub-events.ts";
import type { Options, StorageLike } from "./hub-events.ts";

const here = dirname(fileURLToPath(import.meta.url));
const KEY = "aah_test_collector_key";
const URL_ = "https://hub.example.test/api/events";

function store(): StorageLike & { writes: number; data: Map<string, string> } {
  const data = new Map<string, string>();
  const s = {
    writes: 0,
    data,
    getItem: (k: string) => (data.has(k) ? (data.get(k) as string) : null),
    setItem: (k: string, v: string) => {
      s.writes++;
      data.set(k, v);
    },
    removeItem: (k: string) => void data.delete(k),
  };
  return s;
}

type Call = { url: string; init: { method: string; headers: Record<string, string>; body: string; keepalive: boolean } };

function rig(extra: Partial<Options> = {}, statuses: Array<number | "throw"> = []) {
  const local = store();
  const session = store();
  const calls: Call[] = [];
  const timers: Array<{ fn: () => void; ms: number }> = [];
  let clock = Date.parse("2026-12-01T10:00:00Z");
  let n = 0;
  const options: Options = {
    writeKey: KEY,
    endpoint: URL_,
    storage: local,
    sessionStorage: session,
    consent: "granted",
    flushAt: 1000,
    now: () => (clock += 1000),
    randomHex: (bytes) => (++n).toString(16).padStart(bytes * 2, "0"),
    rand01: () => 0.5,
    schedule: (fn, ms) => timers.push({ fn, ms }),
    location: { pathname: "/pricing", search: "", hostname: "shop.example.test" },
    fetch: async (url, init) => {
      calls.push({ url, init });
      const next = statuses.length ? statuses.shift() : 200;
      if (next === "throw") throw new Error("network down");
      return { ok: (next as number) < 300, status: next as number };
    },
    ...extra,
  };
  return { client: createClient(options), local, session, calls, timers, options };
}

const body = (c: Call) => JSON.parse(c.init.body);

test("before consent nothing is stored and nothing is sent, and on grant the held events go out", async () => {
  const r = rig({ consent: "pending" });
  assert.equal(r.client.track("page_view"), true);
  assert.equal(r.client.track("signup_clicked", { plan: "pro" }), true);
  await r.client.flush();
  assert.equal(r.local.writes + r.session.writes, 0, "no storage write before consent");
  assert.equal(r.calls.length, 0);
  assert.equal(r.client.heldSize(), 2);
  r.client.setConsent("granted");
  await r.client.flush();
  assert.equal(r.calls.length, 1);
  const sent = body(r.calls[0]);
  assert.equal(sent.write_key, KEY);
  assert.deepEqual(sent.batch.map((e: { name: string }) => e.name), ["page_view", "signup_clicked"]);
  assert.match(sent.batch[0].anonymous_id, /^a[0-9a-f]{20}$/);
  assert.equal(sent.batch[0].anonymous_id, sent.batch[1].anonymous_id);
  assert.equal(r.local.getItem("he_aid"), sent.batch[0].anonymous_id);
});

test("a held event keeps the time it happened, not the time consent came", async () => {
  const r = rig({ consent: "pending" });
  r.client.track("page_view");
  r.client.setConsent("granted");
  await r.client.flush();
  assert.equal(body(r.calls[0]).batch[0].ts, "2026-12-01T10:00:01.000Z");
});

test("deny drops what was held, erases the ids and the queue, and stops tracking", async () => {
  const r = rig();
  r.client.identify("user-17");
  r.client.track("page_view");
  assert.ok(r.local.data.size > 0);
  r.client.setConsent("denied");
  assert.equal(r.local.data.size, 0);
  assert.equal(r.session.data.size, 0);
  assert.equal(r.client.queueSize(), 0);
  assert.equal(r.client.track("page_view"), false);
  await r.client.flush();
  assert.equal(r.calls.length, 0);
});

test("the page path never carries a query string or a fragment", async () => {
  const r = rig({ location: { pathname: "/checkout?token=abc#step2", search: "", hostname: "shop.example.test" } });
  r.client.track("page_view");
  await r.client.flush();
  assert.equal(body(r.calls[0]).batch[0].page_path, "/checkout");
});

test("campaign values come from the landing URL and ride on the later events of the visit", async () => {
  const r = rig({ location: { pathname: "/lp", search: "?utm_source=Google&utm_medium=cpc&utm_campaign=winter&gclid=abc123", hostname: "shop.example.test" } });
  r.client.track("page_view");
  // the visitor moves to another page: no query string any more
  (r.options.location as { search: string }).search = "";
  r.client.track("signup");
  await r.client.flush();
  const [a, b] = body(r.calls[0]).batch;
  assert.deepEqual(a.touch, { source: "Google", medium: "cpc", campaign: "winter", click_id_kind: "gclid", click_id: "abc123" });
  assert.deepEqual(b.touch, a.touch);
});

test("a new campaign link replaces the stored touch, and a bare referrer only fills an empty one", async () => {
  const r = rig({ referrer: "https://news.example.org/story" });
  r.client.track("page_view");
  (r.options.location as { search: string }).search = "?utm_source=newsletter&utm_medium=email";
  r.client.track("page_view");
  (r.options.location as { search: string }).search = "";
  r.client.track("page_view");
  await r.client.flush();
  const [first, second, third] = body(r.calls[0]).batch;
  assert.deepEqual(first.touch, { referrer_host: "news.example.org" });
  assert.deepEqual(second.touch, { source: "newsletter", medium: "email" });
  assert.deepEqual(third.touch, { source: "newsletter", medium: "email" });
});

test("a referrer from the site's own host is no touch", () => {
  assert.deepEqual(readTouch("", "https://shop.example.test/home", "shop.example.test"), {});
  assert.deepEqual(readTouch("", "not a url", "shop.example.test"), {});
  assert.deepEqual(readTouch("?fbclid=zz9", "", "shop.example.test"), { click_id_kind: "fbclid", click_id: "zz9" });
});

test("properties that look like personal data are dropped before they are queued", async () => {
  const r = rig();
  assert.equal(r.client.track("form_submitted", { plan: "pro", email: "a@b.test", Phone_Number: "1", nested: { a: 1 }, step: 3 }), true);
  await r.client.flush();
  assert.deepEqual(body(r.calls[0]).batch[0].props, { plan: "pro", step: 3 });
  assert.equal(r.client.droppedCount(), 3);
  for (const k of ["E-mail", "userEmail", "cardNumber", "billing_address", "api_token"]) assert.equal(looksPersonal(k), true, k);
  for (const k of ["plan", "step", "cart_total", "campaign"]) assert.equal(looksPersonal(k), false, k);
});

test("a bad name, bad props or bad money return false and never throw", () => {
  const r = rig();
  assert.equal(r.client.track("Page View"), false);
  assert.equal(r.client.track("1st"), false);
  assert.equal(r.client.track("ok", [1, 2]), false);
  assert.equal(r.client.track("purchase", {}, { valueMinor: 12.5, currency: "USD" }), false);
  assert.equal(r.client.track("purchase", {}, { valueMinor: -1, currency: "USD" }), false);
  assert.equal(r.client.track("purchase", {}, { valueMinor: 100, currency: "usd" }), false);
  assert.equal(r.client.track(undefined as unknown as string), false);
  assert.equal(r.client.queueSize(), 0);
});

test("calls made in the same millisecond keep the order they were made in", async () => {
  const r = rig({ now: () => Date.parse("2026-12-01T10:00:00Z") });
  for (const name of ["page_view", "add_to_cart", "purchase"]) r.client.track(name);
  await r.client.flush();
  const stamps = body(r.calls[0]).batch.map((e: { ts: string }) => e.ts);
  assert.deepEqual(stamps, ["2026-12-01T10:00:00.000Z", "2026-12-01T10:00:00.001Z", "2026-12-01T10:00:00.002Z"]);
});

test("a purchase carries its value in minor units with its currency", async () => {
  const r = rig();
  r.client.track("purchase", { order: "o-1" }, { valueMinor: 4999, currency: "USD" });
  await r.client.flush();
  const e = body(r.calls[0]).batch[0];
  assert.equal(e.value_minor, 4999);
  assert.equal(e.currency, "USD");
});

test("identify stamps the user on later events, and not before consent", async () => {
  const pending = rig({ consent: "pending" });
  assert.equal(pending.client.identify("user-17"), false);
  const r = rig();
  assert.equal(r.client.identify("user-17"), true);
  r.client.track("purchase");
  await r.client.flush();
  const batch = body(r.calls[0]).batch;
  assert.deepEqual(batch.map((e: { name: string }) => e.name), ["identify", "purchase"]);
  assert.ok(batch.every((e: { user_id: string }) => e.user_id === "user-17"));
});

test("a long queue goes out in batches of 50 as text/plain with keepalive", async () => {
  const r = rig();
  for (let i = 0; i < 120; i++) r.client.track("page_view");
  await r.client.flush();
  assert.deepEqual(r.calls.map((c) => body(c).batch.length), [50, 50, 20]);
  for (const c of r.calls) {
    assert.equal(c.url, URL_);
    assert.equal(c.init.method, "POST");
    assert.equal(c.init.headers["content-type"], "text/plain");
    assert.equal(c.init.keepalive, true);
  }
  assert.equal(r.client.queueSize(), 0);
  assert.equal(r.local.getItem("he_q"), "[]");
});

test("a server error or a dead network keeps the queue, backs off with jitter, and the retry resends the same ids", async () => {
  const r = rig({}, [503, "throw", 200]);
  r.client.track("page_view");
  r.client.track("signup");
  await r.client.flush();
  assert.equal(r.client.queueSize(), 2);
  assert.equal(r.timers.at(-1)?.ms, 2000, "first failure: 1000 * 2^1 * (0.5 + 0.5)");
  r.timers.pop()!.fn();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(r.client.queueSize(), 2);
  assert.equal(r.timers.at(-1)?.ms, 4000, "second failure doubles it");
  r.timers.pop()!.fn();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(r.client.queueSize(), 0);
  const ids = r.calls.map((c) => body(c).batch.map((e: { event_id: string }) => e.event_id).join());
  assert.equal(new Set(ids).size, 1, "all three tries carried the same event ids");
});

test("the backoff never passes a minute", async () => {
  const r = rig({}, Array(12).fill(500));
  r.client.track("page_view");
  for (let i = 0; i < 12; i++) {
    await r.client.flush();
    r.timers.pop();
  }
  assert.ok(r.timers.every((t) => t.ms <= 60000));
  assert.equal(r.client.queueSize(), 1);
});

test("a 4xx other than 429 is a never and drops the batch; 429 is a later and keeps it", async () => {
  const dropped = rig({}, [422]);
  dropped.client.track("page_view");
  await dropped.client.flush();
  assert.equal(dropped.client.queueSize(), 0);
  assert.equal(dropped.client.droppedCount(), 1);
  const limited = rig({}, [429]);
  limited.client.track("page_view");
  await limited.client.flush();
  assert.equal(limited.client.queueSize(), 1);
  assert.equal(limited.timers.length > 0, true);
});

test("an explicit flush waits for the send already running and then sends what was queued meanwhile", async () => {
  let release: (() => void) | undefined;
  const gate = new Promise<void>((resolve) => (release = resolve));
  const seen: number[] = [];
  const r = rig({
    consent: "pending",
    fetch: async (_url, init) => {
      seen.push(JSON.parse(init.body).batch.length);
      if (seen.length === 1) await gate;
      return { ok: true, status: 200 };
    },
  });
  r.client.track("page_view");
  r.client.setConsent("granted");               // starts the first send, which is held at the gate
  r.client.track("signup");                      // queued while it is in flight
  const done = r.client.flush();
  release!();
  await done;
  assert.deepEqual(seen, [1, 1]);
  assert.equal(r.client.queueSize(), 0);
});

test("events queued by one page load are sent by the next", async () => {
  const first = rig({ flushAt: 1000 });
  first.client.track("page_view");
  assert.equal(first.client.queueSize(), 1);
  const second = rig({ storage: first.local, sessionStorage: first.session });
  await second.client.flush();
  assert.equal(second.calls.length, 1);
  assert.equal(body(second.calls[0]).batch[0].name, "page_view");
});

test("flushAt sends as soon as enough events are queued", async () => {
  const r = rig({ flushAt: 3 });
  r.client.track("a");
  r.client.track("b");
  assert.equal(r.calls.length, 0);
  r.client.track("c");
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(r.calls.length, 1);
});

test("a beacon is only queued by the browser, so its events are kept until the hub answers", async () => {
  const taken: string[] = [];
  const refuse = rig({ sendBeacon: () => false });
  refuse.client.track("page_view");
  refuse.client.flushOnHide();
  assert.equal(refuse.client.queueSize(), 1);
  const accept = rig({ sendBeacon: (_u, d) => (taken.push(d), true) });
  accept.client.track("page_view");
  accept.client.flushOnHide();
  assert.equal(accept.client.queueSize(), 1, "offline, the browser says yes and the event never arrives");
  assert.equal(JSON.parse(taken[0]).write_key, KEY);
  await accept.client.flush();
  assert.equal(accept.client.queueSize(), 0);
  assert.equal(body(accept.calls[0]).batch[0].event_id, JSON.parse(taken[0]).batch[0].event_id, "the same id, so the hub keeps one");
  const none = rig({ consent: "pending", sendBeacon: (_u, d) => (taken.push(d), true) });
  none.client.track("page_view");
  none.client.flushOnHide();
  assert.equal(taken.length, 1, "no beacon before consent");
});

test("the queue is capped at maxQueue and the oldest events go first", () => {
  const r = rig({ maxQueue: 5 });
  for (let i = 0; i < 9; i++) r.client.track("page_view", { n: i });
  const kept = JSON.parse(r.local.getItem("he_q") as string);
  assert.deepEqual(kept.map((e: { props: { n: number } }) => e.props.n), [4, 5, 6, 7, 8]);
});

test("init registers the pagehide and visibility listeners and flushes through the beacon", () => {
  const listeners: Record<string, () => void> = {};
  const docListeners: Record<string, () => void> = {};
  const beacons: string[] = [];
  const win = {
    localStorage: store(),
    sessionStorage: store(),
    location: { pathname: "/", search: "", hostname: "shop.example.test" },
    document: { referrer: "", visibilityState: "visible", addEventListener: (n: string, f: () => void) => (docListeners[n] = f) },
    navigator: { sendBeacon: (_u: string, d: string) => (beacons.push(d), true) },
    addEventListener: (n: string, f: () => void) => (listeners[n] = f),
  };
  const client = init({ writeKey: KEY, endpoint: URL_, consent: "granted", flushAt: 1000, schedule: () => 0 }, win);
  client.track("page_view");
  assert.equal(typeof listeners.pagehide, "function");
  win.document.visibilityState = "hidden";
  docListeners.visibilitychange();
  assert.equal(beacons.length, 1);
  assert.equal(client.queueSize(), 1);
});

test("the batch the SDK builds is the batch the server's parser is tested with (contract fixture)", async () => {
  const r = rig({ location: { pathname: "/lp", search: "?utm_source=google&utm_medium=cpc&utm_campaign=winter&gclid=abc123", hostname: "shop.example.test" } });
  r.client.identify("user-17");
  r.client.track("page_view");
  r.client.track("add_to_cart", { sku: "sku-9", qty: 2 });
  r.client.track("purchase", { order: "o-1" }, { valueMinor: 4999, currency: "USD" });
  await r.client.flush();
  const built = body(r.calls[0]);
  built.sent_at = "2026-12-01T10:00:00.000Z";
  const path = join(here, "..", "contract", "sample_batch.json");
  if (process.env.UPDATE_CONTRACT) writeFileSync(path, JSON.stringify(built, null, 2) + "\n");
  assert.deepEqual(built, JSON.parse(readFileSync(path, "utf8")));
});

test("the browser file is small and has no module imports left", () => {
  const js = stripTypeScriptTypes(readFileSync(join(here, "hub-events.ts"), "utf8"), { mode: "strip" });
  assert.ok(Buffer.byteLength(js) < 17000, "unminified file is " + Buffer.byteLength(js) + " bytes");
  assert.equal(/^import /m.test(js), false);
});

test("the id is handed out only after consent, and is the one the events carry", async () => {
  const r = rig({ consent: "pending" });
  assert.equal(r.client.id(), null);
  assert.equal(r.local.writes, 0, "asking before consent stores nothing");
  r.client.setConsent("granted");
  const id = r.client.id();
  r.client.track("page_view");
  await r.client.flush();
  assert.ok(id);
  assert.equal(body(r.calls[0]).batch.at(-1).anonymous_id, id);
  r.client.setConsent("denied");
  assert.equal(r.client.id(), null);
});

test("a send still out when the page is hidden does not take the events tracked after it", async () => {
  let answer = (_: { ok: boolean; status: number }) => {};
  const bodies: string[] = [];
  const r = rig({
    fetch: (_u, init) => {
      bodies.push(init.body);
      return bodies.length === 1 ? new Promise((done) => (answer = done)) : Promise.resolve({ ok: true, status: 200 });
    },
    sendBeacon: () => true,
  });
  r.client.track("page_view");
  const first = r.client.flush();
  r.client.flushOnHide();
  r.client.track("purchase");
  answer({ ok: true, status: 200 });
  await first;
  assert.equal(bodies.length, 2, "the purchase was never sent");
  assert.equal(JSON.parse(bodies[1]).batch[0].name, "purchase");
});

test("a batch stays under what a browser will carry, and everything still goes out in order", async () => {
  const r = rig();
  const long = Object.fromEntries(Array.from({ length: 19 }, (_, i) => ["p" + i, "\u00e9".repeat(200)]));
  for (let i = 0; i < 30; i++) r.client.track("product_viewed", { n: i, ...long });
  await r.client.flush();
  for (const call of r.calls) assert.ok(Buffer.byteLength(call.init.body) < 64 * 1024, "a body of " + Buffer.byteLength(call.init.body) + " bytes");
  assert.deepEqual(r.calls.flatMap((c) => body(c).batch.map((e: { props: { n: number } }) => e.props.n)), Array.from({ length: 30 }, (_, i) => i));
  assert.equal(r.client.queueSize(), 0);
});

test("text is cut between whole characters, and a character the hub cannot save is left out", async () => {
  const long = (letter: string) => letter.repeat(199) + "\u{1F600}";
  const r = rig({ location: { pathname: "/", search: "?utm_campaign=" + encodeURIComponent(long("c")) + "&utm_source=news%00letter", hostname: "shop.example.test" } });
  r.client.identify("user-\u00007");
  r.client.track("searched", { q: long("q"), broken: "a\ud800b", whole: "ok \u{1F600}" });
  await r.client.flush();
  const sent = body(r.calls[0]).batch.at(-1);
  assert.equal(sent.props.q, "q".repeat(199));
  assert.equal(sent.props.broken, "ab");
  assert.equal(sent.props.whole, "ok \u{1F600}");
  assert.equal(sent.touch.campaign, "c".repeat(199));
  assert.equal(sent.touch.source, "newsletter");
  assert.equal(sent.user_id, "user-7");
});

test("a browser that blocks site data never throws into the shop's page", () => {
  const win = {
    get localStorage(): never { throw new Error("access is denied"); },
    get sessionStorage(): never { throw new Error("access is denied"); },
    location: { pathname: "/", search: "?utm_source=a", hostname: "shop.example.test" },
    document: { referrer: "", visibilityState: "visible", addEventListener: () => {} },
    navigator: {},
    addEventListener: () => {},
  };
  const client = init({ writeKey: KEY, endpoint: URL_, consent: "granted", flushAt: 1000, schedule: () => 0 }, win);
  assert.equal(client.track("page_view"), true);
  assert.equal(client.identify("user-1"), true);
});

test("a full store never throws, and the visitor keeps one id", () => {
  const full = { getItem: () => null, setItem: () => { throw new Error("quota"); }, removeItem: () => {} };
  const r = rig({ storage: full });
  assert.equal(r.client.identify("user-1"), true);
  assert.equal(r.client.id(), r.client.id());
});

test("two tabs share one queue, so neither writes over what the other is still holding", async () => {
  const local = store();
  const a = rig({ storage: local }, ["throw", "throw", "throw"]);
  const b = rig({ storage: local, randomHex: (bytes) => "b".repeat(bytes * 2 - 2) + String(local.writes % 100).padStart(2, "0") }, ["throw", "throw", "throw"]);
  a.client.track("purchase", undefined, { valueMinor: 4999, currency: "USD" });
  await a.client.flush();
  b.client.track("page_view");
  const names = () => (JSON.parse(local.getItem("he_q") as string) as Array<{ name: string }>).map((e) => e.name).sort();
  assert.deepEqual(names(), ["page_view", "purchase"]);
  // tab A is closed; whoever sends next takes both, and then neither is sent again
  const later = rig({ storage: local });
  await later.client.flush();
  assert.deepEqual(body(later.calls[0]).batch.map((e: { name: string }) => e.name).sort(), ["page_view", "purchase"]);
  assert.deepEqual(names(), []);
  await b.client.flush();
  await later.client.flush();
  assert.equal(later.calls.length, 1);
});
