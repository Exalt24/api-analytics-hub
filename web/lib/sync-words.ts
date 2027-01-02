/**
 * Why a sync failed, in words a person can act on. The server keeps each failure's code and the connector's own words (app/connectors/base.py);
 * those words name exceptions and protocols, so the screen says these first. Where a connector refused something, its words are the only account of
 * what was wrong, so they follow. A code not listed here keeps what was stored.
 */
import type { SyncRun } from "@/lib/api";

const WORDS: Record<string, string> = {
  auth_expired: "The store did not accept the access token. An admin can replace the token on the Access page.",
  auth_revoked: "The store refused access. Check that the app is still installed there and that the store is open.",
  rate_limited: "The store was too busy to answer. Try again in a few minutes.",
  protected_data_denied: "The store does not share order data with this app until the app's developer completes Shopify's customer data form.",
  upstream_broken: "The store sent an answer that could not be read.",
  lease_expired: "The sync stopped before it finished. Try again.",
  connector_error: "Something went wrong during the sync. Try again.",
  unexpected: "Something went wrong on the server. Try again, and tell whoever runs it if it happens again.",
};

const UNREACHED = "The store could not be reached. Try again in a few minutes, or ask an admin to check the store address on the Access page.";

const FAULTY = "The store had a fault of its own and could not answer. Try again in a few minutes.";

/** The codes a connector raises with its own reason. The others carry the retrier's tries or an exception's name, which help nobody. */
const REASONED = new Set(["upstream_broken", "connector_error", "auth_expired", "auth_revoked", "protected_data_denied"]);

// other platforms file a closed shop or a refused account under the same code as Shopify's form
const NOT_SHARED = "The store does not share this data with this app.";

const LONGEST_REASON = 300;

/** One line, cut short: a store that answers with a whole web page has that page in the stored words. */
function reason(detail: string): string {
  const line = detail.replace(/\s+/g, " ").trim();
  if (line.length > LONGEST_REASON) return `${line.slice(0, LONGEST_REASON)}...`;
  // another sentence may follow this one on the screen
  return /[.!?]$/.test(line) ? line : `${line}.`;
}

export function runProblem(run: Pick<SyncRun, "error_code" | "error_detail">): string {
  // a store that never answered, or answered with a server fault, is filed with the busy ones since all are worth trying again. The detail of
  // one that was tried to the end reads "gave up after 3 attempts: ..."
  if (run.error_code === "rate_limited") {
    if (run.error_detail?.includes("transport failure")) return UNREACHED;
    if (/: (LWA )?HTTP 5\d\d/.test(run.error_detail ?? "")) return FAULTY;
  }
  let words = run.error_code ? WORDS[run.error_code] : undefined;
  if (!words) return run.error_detail ?? "";
  if (run.error_code === "protected_data_denied" && run.error_detail && !/protected customer data/i.test(run.error_detail)) words = NOT_SHARED;
  return run.error_detail && REASONED.has(run.error_code as string) ? `${words} Details: ${reason(run.error_detail)}` : words;
}
