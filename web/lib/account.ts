/**
 * Whether the server accepted the saved key, and what its role may do. A page shows this instead of claiming "signed in" the moment a key is typed,
 * and offers no write button to a viewer.
 */
import { useEffect, useState } from "react";
import { withTimeLimit } from "@/lib/time-limit";

export type Account =
  | { state: "none" }
  | { state: "checking" }
  /** `name` and `slug` are the account the key belongs to, so a page can say whose figures it shows. */
  | { state: "ok"; role: string; name?: string; slug?: string }
  | { state: "refused" }
  /** The server could not be asked. Nothing is claimed either way, and each action still answers for itself. */
  | { state: "unchecked" };

export function useAccount(key: string | null | undefined, check: (key: string) => Promise<Account>): Account {
  const [answer, setAnswer] = useState<{ key: string; account: Account } | undefined>(undefined);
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
  }, [key, check]);
  if (!key) return { state: "none" };
  // an answer about an earlier key says nothing about this one
  return answer?.key === key ? answer.account : { state: "checking" };
}

/** True when the role is known to read only. */
export function isViewer(account: Account): boolean {
  return account.state === "ok" && account.role === "viewer";
}

/** True when the write buttons may be offered: a role that writes, or a role the server could not be asked about. */
export function mayWrite(account: Account): boolean {
  return account.state === "unchecked" || (account.state === "ok" && account.role !== "viewer");
}
