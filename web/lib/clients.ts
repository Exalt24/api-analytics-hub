/**
 * The accounts this browser has signed in to, for moving between clients. The keys are kept in localStorage beside the one in use ("apiKey"), and signing out removes
 * all of them. Browser only.
 */
export type KeptClient = { key: string; name: string; slug: string; role: string };

const KEPT = "apiClients";

export function keptClients(): KeptClient[] {
  try {
    const list: unknown = JSON.parse(window.localStorage.getItem(KEPT) ?? "[]");
    return Array.isArray(list)
      ? list.filter((c): c is KeptClient => typeof c === "object" && c !== null && ["key", "name", "slug", "role"].every((f) => typeof (c as Record<string, unknown>)[f] === "string"))
      : [];
  } catch {
    return [];
  }
}

/** Keep an accepted key under its account. A newer key for the same account and role takes the older one's place. */
export function rememberClient(client: KeptClient): KeptClient[] {
  const list = [...keptClients().filter((c) => c.key !== client.key && !(c.slug === client.slug && c.role === client.role)), client].sort((a, b) => a.name.localeCompare(b.name) || a.role.localeCompare(b.role));
  window.localStorage.setItem(KEPT, JSON.stringify(list));
  return list;
}

export function forgetClients(): void {
  window.localStorage.removeItem(KEPT);
}
