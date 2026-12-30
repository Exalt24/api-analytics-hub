// The outside timer of the hub's sync clock: a free host sleeps when idle, so this wakes it and asks it to run what is due (POST /api/webhooks/tick).
// The timer is a Durable Object alarm, which costs none of the five cron triggers a free Cloudflare account has. Any request to the worker arms it if it is not armed.
export const EVERY_MS = 6 * 60 * 60 * 1000;

export class Clock {
  constructor(state, env, send = fetch) {
    this.state = state;
    this.env = env;
    this.send = send;
  }

  async alarm() {
    // the next one is set first, so a hub that is down never stops the clock
    await this.state.storage.setAlarm(Date.now() + EVERY_MS);
    try {
      await tick(this.env, this.send);
    } catch (error) {
      console.log(String(error));
    }
  }

  async fetch() {
    let next = await this.state.storage.getAlarm();
    if (next === null) {
      next = Date.now() + 1000;
      await this.state.storage.setAlarm(next);
    }
    return Response.json({ nextTick: new Date(next).toISOString() });
  }
}

export default {
  async fetch(request, env) {
    return env.CLOCK.get(env.CLOCK.idFromName("hub")).fetch(request);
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
