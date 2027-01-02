/** Changes sent and not yet answered. Kept outside any page, since leaving a page does not stop the server doing what it was asked. */
const going = new Map<string, Promise<unknown>>();

/** The same change asked for again while it is on its way is that one, not a second. */
export function once<T>(who: string, method: string, path: string, body: unknown, send: () => Promise<T>): Promise<T> {
  const id = JSON.stringify([who, method, path, body ?? null]);
  const sent = going.get(id) as Promise<T> | undefined;
  if (sent) return sent;
  const mine = send().finally(() => going.delete(id));
  going.set(id, mine);
  return mine;
}

export const writesGoing = () => [...going.values()];
