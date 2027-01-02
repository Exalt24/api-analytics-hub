/** A key stands for one thing sent: pressed again it makes nothing twice, and anything else gets a key of its own. */
export const newKey = () => `web-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;

/** Things asked to be sent whose answer has not come. Kept outside the page, so that the same words typed again after leaving it are the same send and not a second. */
const waiting = new Map<string, string>();

export function keyFor(asked: string): string {
  let key = waiting.get(asked);
  if (!key) waiting.set(asked, (key = newKey()));
  return key;
}

export const answered = (asked: string) => void waiting.delete(asked);
