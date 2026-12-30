/**
 * How the browser asks this app's own server to do something (app/api/calls/[name]/route.ts).
 *
 * NOT SERVER ACTIONS. Next dispatches those one at a time for each page, so one call that was never answered held every later one back:
 * Stop and the time limit freed the button and nothing more, and a change pressed meanwhile was sent only when the stuck call ended.
 * A request of its own for each call is sent at once, and can be given up on.
 */
import { keyRefused } from "@/lib/key-refused";
import { withTimeLimit } from "@/lib/time-limit";

export async function call<T>(name: string, raw: unknown, stop?: AbortSignal): Promise<T> {
  return withTimeLimit(async (limit) => {
    const gaveUp = new AbortController();
    for (const signal of [limit, stop]) {
      if (signal?.aborted) gaveUp.abort();
      signal?.addEventListener("abort", () => gaveUp.abort(), { once: true });
    }
    const res = await fetch(`/api/calls/${name}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(raw), cache: "no-store", signal: gaveUp.signal });
    if (!res.ok) throw new Error(`the server answered ${res.status}`);
    const answer = (await res.json()) as T;
    if ((answer as { code?: unknown } | null)?.code === "unauthorized") keyRefused();
    return answer;
  });
}
