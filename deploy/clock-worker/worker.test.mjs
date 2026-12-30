import { test } from "node:test";
import assert from "node:assert/strict";
import { tick } from "./worker.js";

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
