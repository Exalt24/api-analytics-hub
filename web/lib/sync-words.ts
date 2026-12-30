/**
 * Why a sync failed, in words a person can act on. The server keeps each failure's code and the connector's own words (app/connectors/base.py);
 * those words name exceptions and protocols, so the screen says these instead. A code not listed here keeps what was stored.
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

const UNREACHED = "The store could not be reached. Check the store address on the Access page, or try again in a few minutes.";

export function runProblem(run: Pick<SyncRun, "error_code" | "error_detail">): string {
  // a store that never answered is filed with the busy ones, since both are worth trying again
  if (run.error_code === "rate_limited" && run.error_detail?.startsWith("transport failure")) return UNREACHED;
  return (run.error_code && WORDS[run.error_code]) || (run.error_detail ?? "");
}
