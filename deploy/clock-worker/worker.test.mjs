import { test } from "node:test";
import assert from "node:assert/strict";
import { Clock, EVERY_MS, RETRY_MS, tick } from "./worker.js";

const env = { HUB_URL: "https://hub.example.test", TICK_SECRET: "s" };
const answers = (...codes) => {
  const seen = [];
  return { seen, send: async (url, init) => { seen.push([url, init.headers.authorization]); return { status: codes[Math.min(seen.length, codes.length) - 1] }; } };
};
/** A hub that takes the tick and says when its next post is due. */
const due = (at, during = async () => {}) => async () => {
  await during();
  return { status: 202, json: async () => ({ accepted: true, next_due: at === null ? null : new Date(at).toISOString() }) };
};
const HOUR = 60 * 60 * 1000;
const near = (got, wanted) => assert.ok(Math.abs(got - wanted) < 10_000, `armed for ${new Date(got).toISOString()}, wanted ${new Date(wanted).toISOString()}`);

test("a waking host is asked again until it takes the tick", async () => {
  const hub = answers(502, 202);
  assert.equal((await tick(env, hub.send, async () => {})).status, 202);
  assert.deepEqual(hub.seen, [["https://hub.example.test/api/webhooks/tick", "Bearer s"], ["https://hub.example.test/api/webhooks/tick", "Bearer s"]]);
});

test("a wrong secret is not tried again and fails the run", async () => {
  const hub = answers(401);
  await assert.rejects(tick(env, hub.send, async () => {}), /401/);
  assert.equal(hub.seen.length, 1);
});

const stored = (alarm = null) => {
  const kept = new Map();
  return { storage: { getAlarm: async () => alarm, setAlarm: async (at) => { alarm = at; }, get: async (key) => kept.get(key), put: async (key, value) => { kept.set(key, value); }, delete: async (key) => kept.delete(key), get at() { return alarm; } } };
};
const told = (at, secret = "s") => new Request("https://clock.example.test/", { method: "POST", headers: { authorization: `Bearer ${secret}` }, body: JSON.stringify({ at: new Date(at).toISOString() }) });

test("the first request arms the clock and a second one leaves it", async () => {
  const state = stored();
  const clock = new Clock(state, env);
  const first = await (await clock.fetch()).json();
  const armed = state.storage.at;
  assert.ok(armed > Date.now() - 1000);
  assert.deepEqual(await (await clock.fetch()).json(), first);
  assert.equal(state.storage.at, armed);
});

test("an alarm sets the next one even when the hub refuses the tick", async () => {
  const state = stored(1);
  const hub = answers(401);
  await new Clock(state, env, hub.send).alarm();
  assert.equal(hub.seen.length, 1);
  assert.ok(state.storage.at >= Date.now() + EVERY_MS - 5000);
});
test("the alarm is armed for the next post the hub names, and for six hours when none waits", async () => {
  const at = Date.now() + HOUR;
  const state = stored(1);
  await new Clock(state, env, due(at)).alarm();
  near(state.storage.at, at);
  await new Clock(state, env, due(null)).alarm();
  near(state.storage.at, Date.now() + EVERY_MS);
});

test("a post queued between two ticks pulls the alarm forward, and only for the hub's own secret", async () => {
  const state = stored(Date.now() + EVERY_MS);
  const clock = new Clock(state, env);
  const armed = state.storage.at;
  assert.equal((await clock.fetch(told(Date.now() + HOUR, "guess"))).status, 401);
  assert.equal(state.storage.at, armed);
  const at = Date.now() + 2 * HOUR;
  assert.equal((await clock.fetch(told(at))).status, 200);
  near(state.storage.at, at);
  await clock.fetch(told(at + HOUR)); // a later post leaves the earlier one its time
  near(state.storage.at, at);
});

test("a post further off than the next tick keeps its time through the ticks before it", async () => {
  const at = Date.now() + 9 * HOUR;
  const state = stored(Date.now() + EVERY_MS);
  await new Clock(state, env).fetch(told(at));
  near(state.storage.at, Date.now() + EVERY_MS);
  const hub = answers(401);
  await new Clock(state, env, hub.send).alarm(); // the tick is refused: what was heard is not forgotten
  near(state.storage.at, Date.now() + EVERY_MS);
  assert.equal(await state.storage.get("due"), at);
});

test("a tick that fails while a post is due is asked again in minutes", async () => {
  const state = stored(Date.now() + EVERY_MS);
  const clock = new Clock(state, env, answers(401).send);
  await clock.fetch(told(Date.now() - 1000));
  await clock.alarm();
  near(state.storage.at, Date.now() + RETRY_MS);
});

test("a post reported while a tick runs is not lost under the hub's older answer", async () => {
  const at = Date.now() + HOUR;
  const state = stored(1);
  const clock = new Clock(state, env, due(null, () => clock.fetch(told(at))));
  await clock.alarm();
  near(state.storage.at, at);
});

test("a time already here is not asked for over and over", async () => {
  const state = stored(1);
  await new Clock(state, env, due(Date.now() - 1000)).alarm();
  assert.ok(state.storage.at >= Date.now() + 4000);
});