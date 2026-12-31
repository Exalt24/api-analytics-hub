/**
 * Whether the server accepted the saved key, and what its role may do. A page shows this instead of claiming "signed in" the moment a key is typed,
 * and offers no write button to a viewer.
 */
import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { KEY_REFUSED } from "@/lib/key-refused";
import { withTimeLimit } from "@/lib/time-limit";

export type Account =
  | { state: "none" }
  | { state: "checking" }
  /** `name` and `slug` are the account the key belongs to, so a page can say whose figures it shows. */
  | { state: "ok"; role: string; name?: string; slug?: string; downloads?: boolean; reportsFrom?: string | null }
  | { state: "refused" }
  /** The server could not be asked. Nothing is claimed either way, and each action still answers for itself. */
  | { state: "unchecked" };

/** How often a key that could not be checked is asked about again. */
export const RECHECK_MS = 5000;

export function useAccount(key: string | null | undefined, check: (key: string) => Promise<Account>, heard?: unknown): Account {
  const [answer, setAnswer] = useState<{ key: string; account: Account } | undefined>(undefined);
  // `heard` is whatever the page last got from the server. A key that could not be checked is checked once more for each such answer,
  // so that Try again checks the key as well as the figures.
  const [attempt, setAttempt] = useState(0);
  const tried = useRef<unknown>(undefined);
  const unchecked = answer !== undefined && answer.key === key && answer.account.state === "unchecked";
  useEffect(() => {
    if (!unchecked || !heard || tried.current === heard) return;
    tried.current = heard;
    setAttempt((n) => n + 1);
  }, [unchecked, heard]);
  // and again every few seconds, so a page opened during an outage stops offering what the key may not do once the server is back
  useEffect(() => {
    if (!unchecked) return;
    const timer = setInterval(() => setAttempt((n) => n + 1), RECHECK_MS);
    return () => clearInterval(timer);
  }, [unchecked]);
  // a key can be revoked while the page is open: a request refused for it asks about it again
  useEffect(() => {
    const again = () => setAttempt((n) => n + 1);
    window.addEventListener(KEY_REFUSED, again);
    return () => window.removeEventListener(KEY_REFUSED, again);
  }, []);
  useEffect(() => {
    if (!key) {
      setAnswer(undefined);
      return;
    }
    let current = true;
    void withTimeLimit(() => check(key))
      .catch((): Account => ({ state: "unchecked" }))
      .then((account) => {
        if (current) setAnswer({ key, account });
      });
    return () => {
      current = false;
    };
  }, [key, check, attempt]);
  // an answer about an earlier key says nothing about this one
  const account: Account = !key ? { state: "none" } : answer?.key === key ? answer.account : { state: "checking" };
  // the role is kept for the parts of a page that do not ask for it, like the links at the top; an answer still on its way changes nothing
  const known = account.state === "ok" ? account.role : account.state === "none" || account.state === "refused" ? null : undefined;
  useEffect(() => {
    if (known !== undefined) tellRole(known);
  }, [known]);
  return account;
}

let lastRole: string | null = null;
const listeners = new Set<() => void>();

function tellRole(role: string | null): void {
  if (role === lastRole) return;
  lastRole = role;
  listeners.forEach((hear) => hear());
}

/** The role of the key in use, as the page last learned it; null when there is no key or it is not known. */
export function useRole(): string | null {
  return useSyncExternalStore(
    (hear) => {
      listeners.add(hear);
      return () => listeners.delete(hear);
    },
    () => lastRole,
    () => null,
  );
}

/** True when the role is known to read only. */
export function isViewer(account: Account): boolean {
  return account.state === "ok" && account.role === "viewer";
}

/** False only when the server has said this key takes no files. */
export function mayDownload(account: Account): boolean {
  return !(account.state === "ok" && account.downloads === false);
}

/** True when the write buttons may be offered: a role that writes, or a role the server could not be asked about. */
export function mayWrite(account: Account): boolean {
  return account.state === "unchecked" || (account.state === "ok" && account.role !== "viewer");
}
