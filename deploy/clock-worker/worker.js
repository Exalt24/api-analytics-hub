// The outside timer of the hub's sync clock: a free host sleeps when idle, so this wakes it and asks it to run what is due (POST /api/webhooks/tick).
// The timer is a Durable Object alarm, which costs none of the five cron triggers a free Cloudflare account has. Any request to the worker arms it if it is not armed.
// It ticks every six hours, and sooner when a social post is due: the hub names that time in the tick's answer, and posts {at} here when one is queued.
export const EVERY_MS = 6 * 60 * 60 * 1000;
/** How soon a failed tick is asked again while a post is waiting on it. */
export const RETRY_MS = 5 * 60 * 1000;
/** A tick lands just after the time asked for, never just before it, and never within a few seconds of the last. */
const AFTER_MS = 2000;
const GAP_MS = 5000;

export class Clock {
  constructor(state, env, send = fetch) {
    this.state = state;
    this.env = env;
    this.send = send;
  }

  /** Remember that something is due at `at`, and ring by then. The earliest time heard is the one kept. */
  async want(at) {
    const due = await this.state.storage.get("due");
    if (due === undefined || at < due) await this.state.storage.put("due", at);
    const ring = Math.max(at + AFTER_MS, Date.now() + GAP_MS);
    const armed = await this.state.storage.getAlarm();
    if (armed === null || ring < armed) await this.state.storage.setAlarm(ring);
  }

  async alarm() {
    // the next one is set first, so a hub that is down never stops the clock
    await this.state.storage.setAlarm(Date.now() + EVERY_MS);
    const waiting = await this.state.storage.get("due");
    // taken out before the tick, so that a time reported while it runs is not lost under the hub's older answer
    await this.state.storage.delete("due");
    try {
      const { nextDue } = await tick(this.env, this.send);
      if (nextDue !== null) await this.want(nextDue);
    } catch (error) {
      console.log(String(error));
      if (waiting !== undefined) await this.want(waiting <= Date.now() ? Date.now() + RETRY_MS : waiting);
    }
  }

  async fetch(request) {
    if (request?.method === "POST") {
      if (request.headers.get("authorization") !== `Bearer ${this.env.TICK_SECRET}`) return new Response(null, { status: 401 });
      const at = Date.parse((await request.json().catch(() => null))?.at);
      if (Number.isNaN(at)) return new Response(null, { status: 400 });
      await this.want(at);
    }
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
  let answer;
  for (let attempt = 0; attempt < 3; attempt += 1) {
    try {
      answer = await send(`${env.HUB_URL}/api/webhooks/tick`, { method: "POST", headers: { authorization: `Bearer ${env.TICK_SECRET}` }, signal: AbortSignal.timeout(90_000) });
      status = answer.status;
    } catch {
      status = 0;
    }
    if (status === 202 || status === 401 || status === 503) break;
    await pause(20_000);
  }
  console.log(`tick answered ${status}`);
  if (status !== 202) throw new Error(`the hub answered ${status}`);
  // a hub that names no time, or an answer that cannot be read, leaves the clock to its six hours
  let nextDue = NaN;
  try {
    nextDue = Date.parse((await answer.json()).next_due);
  } catch {}
  return { status, nextDue: Number.isNaN(nextDue) ? null : nextDue };
}
