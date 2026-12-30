// The outside timer of the hub's sync clock: a free host sleeps when idle, so this wakes it and asks it to run what is due (POST /api/webhooks/tick).
export default {
  async scheduled(_event, env, ctx) {
    ctx.waitUntil(tick(env));
  },
};

// A sleeping host takes up to a minute to answer, and its first answer may be a gateway error, so this asks more than once.
export async function tick(env, send = fetch, pause = (ms) => new Promise((done) => setTimeout(done, ms))) {
  let status = 0;
  for (let attempt = 0; attempt < 3; attempt += 1) {
    try {
      status = (await send(`${env.HUB_URL}/api/webhooks/tick`, { method: "POST", headers: { authorization: `Bearer ${env.TICK_SECRET}` }, signal: AbortSignal.timeout(90_000) })).status;
    } catch {
      status = 0;
    }
    if (status === 202 || status === 401 || status === 503) break;
    await pause(20_000);
  }
  console.log(`tick answered ${status}`);
  if (status !== 202) throw new Error(`the hub answered ${status}`);
  return status;
}
