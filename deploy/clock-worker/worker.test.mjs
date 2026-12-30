import { test } from "node:test";
import assert from "node:assert/strict";
import { Clock, EVERY_MS, tick } from "./worker.js";

const env = { HUB_URL: "https://hub.example.test", TICK_SECRET: "s" };
const answers = (...codes) => {
  const seen = [];
  return { seen, send: async (url, init) => { seen.push([url, init.headers.authorization]); return { status: codes[Math.min(seen.length, codes.length) - 1] }; } };
};

test("a waking host is asked again until it takes the tick", async () => {
  const hub = answers(502, 202);
  assert.equal(await tick(env, hub.send, async () => {}), 202);
  assert.deepEqual(hub.seen, [["https://hub.example.test/api/webhooks/tick", "Bearer s"], ["https://hub.example.test/api/webhooks/tick", "Bearer s"]]);
});

test("a wrong secret is not tried again and fails the run", async () => {
  const hub = answers(401);
  await assert.rejects(tick(env, hub.send, async () => {}), /401/);
  assert.equal(hub.seen.length, 1);
});

const stored = (alarm = null) => ({ storage: { getAlarm: async () => alarm, setAlarm: async (at) => { alarm = at; }, get at() { return alarm; } } });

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