/**
 * A time limit on work that would otherwise leave a button spinning for as long as the other side stays silent.
 *
 * The signal aborts a fetch or a model call. A Server Action cannot be aborted from the browser, so its late
 * answer is simply ignored.
 */

/** How long the browser waits before it gives up: long enough for a free backend that is waking from sleep. */
export const WAIT_LIMIT_MS = 90_000;

export class TookTooLong extends Error {
  constructor() {
    super("took too long");
    this.name = "TookTooLong";
  }
}

export async function withTimeLimit<T>(work: (signal: AbortSignal) => PromiseLike<T>, ms: number = WAIT_LIMIT_MS): Promise<T> {
  const controller = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;
  const limit = new Promise<never>((_, reject) => {
    timer = setTimeout(() => {
      // reject first: aborting makes the work fail too, and the reason the caller sees must be the time limit
      reject(new TookTooLong());
      controller.abort();
    }, ms);
  });
  try {
    return await Promise.race([work(controller.signal), limit]);
  } finally {
    clearTimeout(timer);
  }
}
