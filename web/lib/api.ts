/**
 * The only place that knows how to talk to the backend.
 *
 * ONE MODULE ON PURPOSE. Every fetch in the app goes through here, so the base
 * URL, the bearer token, the error shape and the response types are defined once.
 * When a professional design is dropped in later, the components change and this
 * does not, which is the "well-structured frontend architecture" the brief asks
 * for rather than a folder of pretty components each doing its own fetch.
 *
 * NOTHING IS CACHED. The backend already reads from stored snapshots, so caching
 * here would only add a second staleness layer on top of the sync interval, and
 * then "the number is wrong" has two possible causes instead of one.
 */

import { TookTooLong, withTimeLimit } from "@/lib/time-limit";
import { keyRefused } from "@/lib/key-refused";
import { once } from "@/lib/writes";

const BASE = process.env.NEXT_PUBLIC_API_BASE ?? "http://127.0.0.1:8000";

export type KpiPoint = {
  observed_on: string;
  metric_key: string;
  value_numeric: number;
  currency: string | null;
};

export type SearchRow = { query: string; clicks: number; impressions: number; position: number | null; similarity?: number };
/** The search queries the synced properties were found by (app/api/search.py). */
export type SearchQueries = { days: number; since?: string | null; top: SearchRow[]; like: SearchRow[] | null };

/** One message a store sent the server, and what became of the sale report it led to (app/api/shopify_webhook.py). */
export type StoreDelivery = { received_at: string; topic: string; order_id: string | null; conversion: "sent" | "skipped" | "failed" | null; conversion_note: string | null; store: string };

/** Social publishing as the server holds it (app/api/social.py). */
export type Social = {
  can_connect: boolean;
  networks: Record<string, { key: string; label: string; secret: boolean; hint?: string }[]>;
  /** `connected` is false for an account the server holds no way to sign in with. */
  /** `problem` says the network no longer takes the account's sign-in. An API not yet updated sends none. */
  accounts: { id: string; network: string; account: string; connected?: boolean; problem?: string }[];
  /** Every post still to go out, soonest first, then the newest of the others; `older` says whether there are more of those. */
  posts: SocialPost[];
  older?: boolean;
};

export type SocialPost = {
  id: string; account_id: string; text: string; title: string; image_url: string; link: string; publish_at: string; state: string; result: string;
  url?: string | null; detail: string; network: string; account: string;
  posted_again?: boolean;
};

export type NewPost = { account_id: string; text: string; title: string; image_url: string; link: string; publish_at?: string; key?: string; replaces?: string };

/** Texting as the server holds it (app/api/sms.py). */
export type Texting = {
  can_send: boolean;
  brands: { brand_id: string; type: string; status: string; tax_id?: string | null }[];
  campaigns: { campaign_id: string; brand_id: string; use_case: string; marketing: boolean; status: string; opt_out_reply?: string; help_reply?: string }[];
  numbers: { number: string; campaign_id: string }[];
  opt_ins: number;
  opt_outs: number;
  /** Who agreed and who stopped, newest first; a stop with no agreement has no campaign. */
  consents: { recipient: string; campaign_id: string | null; time_zone: string | null; agreed_at: string | null; stopped_at: string | null; stopped_by: "reply" | "staff" | null }[];
  messages: { key: string; from_number: string; to_number: string; body: string; segments: number; state: string; detail: string; created_at: string; parts_sent?: number }[];
  inbound: { from_number: string; to_number: string; body: string; received_at: string; asks_to_stop?: boolean }[];
  /** Whether there are more texts or replies than were asked for. */
  older_texts?: boolean;
  older_replies?: boolean;
};

/** The words of a brand or a campaign that a person can change, as the server holds them. */
export type BrandWords = { type: string; tax_id?: string | null };
export type CampaignWords = { use_case: string; marketing: boolean; opt_out_reply: string; help_reply: string };

export type MetricInfo = { label: string; unit: "minor_currency" | "count" | "ratio" | "seconds" | "milli_count"; kind: "gauge" | "delta" };

export type KpiResponse = {
  window_days: number;
  metrics: string[];
  /** Name, unit and kind of every metric in `points` (app/api/main.py MetricInfo). */
  catalog?: Record<string, MetricInfo>;
  points: KpiPoint[];
  /** The chosen connection's newest sync; with all of them, the connection that has waited longest. */
  last_synced_at: string | null;
  /** The server's date, whose figures are still coming in. */
  today?: string | null;
  /** The days before the window, as many again, to compare it with. */
  earlier_points?: KpiPoint[];
  /** The first day anything is stored for. */
  history_from?: string | null;
  /** The first day the store's own figures begin. */
  store_from?: string | null;
  /** The stores that begin on `store_from`, when there is more than one store. */
  store_from_names?: string[];
  /** The stores not read in full from `read_to` on, when there is more than one store. */
  read_to_names?: string[];
  /** For a calendar month, the figures an account began part way through it. */
  late?: { metric_key: string; label: string; first: string; accounts: string[] }[];
  /** Connected stores never read yet, which the totals on all connections leave out. */
  unread_stores?: string[];
  /** The first day at least one store has not been read in full. */
  read_to?: string | null;
  disconnected?: { label: string; last: string }[];
};

export type Connection = {
  id: string;
  platform: string;
  external_account: string;
  display_name: string | null;
  status: string;
  token_expires_at: string | null;
  /** Why the clock stopped reading it, when it has. */
  paused_reason?: string | null;
};

export type SyncRun = {
  id: string;
  connection_id: string;
  trigger: string;
  status: string;
  started_at: string | null;
  finished_at: string | null;
  rows_written: number;
  api_calls: number;
  throttle_waits: number;
  error_code?: string | null;
  error_detail: string | null;
};

/** One request to sign, as the agency sees it (app/api/esign.py). */
export type SigningRow = {
  id: string;
  document_name: string;
  signer_name: string;
  signer_email: string;
  status: "pending" | "signed" | "declined" | "expired" | "withdrawn";
  created_at: string;
  expires_at: string;
  signed_at?: string | null;
  declined_at?: string | null;
  decline_reason?: string | null;
  withdrawn_at?: string | null;
  /** When the client first opened it, and the label of the key that signed it. */
  opened_at?: string | null;
  signed_with?: string | null;
  /** The sign page on the client's portal, or null when the portals are not set up. The hub sends no email. */
  client_link: string | null;
};

export type AccessKey = { id: string; label: string; role: "viewer" | "operator" | "admin" | "collector"; created_at: string; revoked_at: string | null; current: boolean; stops_on?: string | null; downloads?: boolean; reports_from?: string | null; expired?: boolean; last_used_at?: string | null };
/** What a new key may be limited to (app/access_rules.py). Left out, it has no limit. */
export type KeyLimits = { stops_on?: string; time_zone?: string; downloads?: boolean; reports_from?: string };

/** What an admin sees of the account's access (app/api/access.py). */
export type Access = { portal_url: string | null; can_connect_store: boolean; can_add_client: boolean; keys: AccessKey[]; stores?: Store[]; connections?: PlatformAccount[]; disconnected?: Disconnected[] };
/** A connected account on any platform but Shopify, whose stores are listed on their own. */
export type PlatformAccount = { id: string; platform: string; account: string; name: string | null; notice?: string | null };
/** What one platform asks for, as the server's registry says it (app/api/platforms.py). */
export type PlatformField = { key: string; label: string; secret: boolean; hint: string; optional: boolean; note?: string | null };
export type Platform = { platform: string; label: string; metrics: string[]; fields: PlatformField[]; steps?: string[]; link?: { text: string; url: string; field: string } | null; movable?: boolean };
/** `sign_in`: how the connection signs in to the store, in a few words (app/connectors/shopify_access.py). */
export type Store = { id: string; shop: string; name: string | null; sign_in?: string | null };
/** A store or account that was disconnected and whose saved figures are still held. */
export type Disconnected = { id: string; platform: string; account: string; name: string | null };
export type DisconnectedStore = { figures_kept: boolean; draft_lines_removed?: number; draft_orders_cancelled?: number };
/** One of the three ways into a Shopify store: an access token, a Dev Dashboard app's client ID and secret, or those with a refresh token. */
export type StoreSignIn = { access_token?: string; client_id?: string; client_secret?: string; refresh_token?: string };

/** The flows that act (app/api/automations.py). */
/** `steps` is what a person does at the vendor before there is anything to paste; `link` is a page there, its address holding what was typed in `field` where it says {value}. */
export type Tool = {
  tool: string;
  label: string;
  does: string;
  fields: PlatformField[];
  steps?: string[];
  link?: { text: string; url: string; field: string } | null;
  connected: { account: string; problem: string | null; notice?: string | null; hook_path: string | null; since: string } | null;
};
export type ShipmentRow = {
  order_id: string;
  tracking_number: string;
  status: string;
  tracking_status: string | null;
  note: string | null;
  task_status: string | null;
  task_id: string | null;
  customer_told: boolean;
  /** The number the customer last heard, which is not always the one on the row. */
  told_number: string | null;
  /** What 17TRACK asks for before it will follow the parcel. */
  needs: "carrier" | "number" | "field" | null;
  delivered_at: string | null;
  updated_at: string;
};
/** `was`: the number the screen showed when a followed order is edited. */
export type Carrier = { code: number; name: string; country: string };
export type NewShipment = { order_id: string; tracking_number: string; email?: string; carrier?: number; was?: string };
export type ReceiptRow = {
  id: string;
  name: string;
  source: "upload" | "dropbox";
  fields: Record<string, { amount: string; confidence: number }>;
  problems: string[];
  status: "ok" | "needs_review" | "confirmed";
  filed_path: string | null;
  filed_link: string | null;
  /** The picture or PDF is held here and can be downloaded. */
  has_file?: boolean;
  filing_problem: string | null;
  vendor: string | null;
  receipt_date: string | null;
  currency: string | null;
  /** False when nothing was read off the file. */
  readable: boolean;
  created_at: string;
};
/** Only what was changed; an empty text takes the value away. */
export type ReceiptEdit = { figures: Record<string, string>; vendor?: string; receipt_date?: string; currency?: string; seen?: Record<string, string> };
/** A file in the watched folder that was not taken. */
export type SkippedFile = { id: string; name: string; reason: string; at: string };
export type AdPolicy = { min_spend: number; dead_spend: number; budget_ceiling: number };
export type AdPlan = {
  id: string;
  since: string;
  until: string;
  currency: string;
  stats: { ad_id: string; adset_id: string; label: string; reason: string; rank: number | null; spend: number; purchases: number; value: number; impressions: number; tail_spend: number; roas_bp: number | null }[];
  policy: { min_spend: number; dead_spend: number; budget_ceiling: number; dead_days: number; min_purchases: number; min_impressions: number; winner_roas_pct: number };
  names: { ads?: Record<string, string>; adsets?: Record<string, string> };
  actions: { key: string; kind: "PAUSE_AD" | "SCALE_ADSET"; object_id: string; before: string; after: string; reason: string }[];
  notes: string[];
  campaigns: { id: string; name: string; status: string | null; spend_cap: string | null; cap_unknown?: boolean }[];
  trigger: "person" | "clock";
  created_at: string;
  applied_at: string | null;
  /** Why the figures are left out for this key; absent when they are shown. */
  withheld?: string;
};
export type AdWrite = { kind: string; object_id: string; before: string; after: string; outcome: string; detail: string; at: string };
/** `campaigns` are as they are now. `currency` is the ad account's money; both are left out when there is nothing to say. */
export type AdsState = { plan: AdPlan | null; daily: boolean; writes: AdWrite[]; campaigns?: AdPlan["campaigns"]; currency?: string };
export type AdResult = { dry_run: boolean; writes?: { outcome: string }[]; skipped?: string[]; stopped_by?: string | null; applied?: number; unknown?: number; problems?: string[] };
export type CommentRules = { reply_rules?: { name: string; keywords: string[]; reply: string }[]; hide_keywords?: string[]; review_keywords?: string[]; hide_links?: boolean };
export type QueuedComment = {
  comment_id: string;
  message: string;
  reason: string;
  suggested: "reply" | "hide" | "review" | null;
  suggested_reply: string | null;
  created_at: string;
  author?: string | null;
  written_at?: string | null;
  permalink?: string | null;
  post_message?: string | null;
};
export type DoneComment = { action: string; comment_id: string; state: string; at: string; message: string | null; reply: string | null; error: string | null; author?: string | null; written_at?: string | null; post_message?: string | null };
export type CommentsState = { rules: CommentRules; auto: boolean; queue: QueuedComment[]; waiting?: number; done: DoneComment[] };
export type CommentOutcome = { done?: boolean; message?: string; status?: string };
export type DisputeItem = {
  connection_id: string;
  store: string;
  dispute_id: string;
  order_id: string;
  order_name: string | null;
  reason: string;
  amount: number;
  currency: string;
  evidence_due_by: string | null;
  bucket: string;
  hours_left: number | null;
  contact_customer_first: boolean;
  /** The items the thing itself was given for. */
  have: string[];
  missing: string[];
  /** The missing items a date, an amount or a count was typed about. An API that is not yet updated sends none. */
  noted?: string[];
  /** What a person typed, as typed. */
  typed: Record<string, string | number>;
  /** What the packet holds, typed or followed. */
  facts: Record<string, unknown>;
};
export type OtherDispute = { connection_id: string; store: string; dispute_id: string; order_id: string; order_name: string | null; status: string; reason: string | null; amount: number; currency: string; finalized_on: string | null };
/** An open dispute of a store that was disconnected, whose date for evidence is still ahead. */
export type LeftDispute = { connection_id: string; store: string; dispute_id: string; order_id: string; order_name: string | null; amount: number; currency: string; evidence_due_by: string; bucket: string };
export type DisputeDesk = {
  queue: DisputeItem[];
  /** An API not yet updated sends none. */
  left?: LeftDispute[];
  others: OtherDispute[];
  stats: { total: number; win_rate_pct: number | null; at_stake: Record<string, number> };
  evidence: Record<string, string>;
  stores: { connection_id: string; store: string; read_at: string | null; problem: string | null }[];
};

/** The account's monthly report email (app/api/reports.py). */
export type MailSchedule = { email: string; day_of_month: number; enabled: boolean };
/** `stores`: how many the email covers. `problem`: what stopped the last send, or what it left out. */
export type MailScheduleState = { available: boolean; mail_set: boolean; schedule: MailSchedule | null; last_sent: string | null; stores?: number; decks?: { connection_id: string; name: string }[]; problem?: string | null; stale_month?: string | null; stale_decks?: { connection_id: string; name: string }[] };

export type NewSigning = { document_b64: string; document_name: string; signer_name: string; signer_email: string; expires_in_hours: number; key?: string };

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
    /** The server's names of the fields it refused, so a form can mark the box. */
    readonly fields: readonly string[] = [],
  ) {
    super(message);
  }
}

function token(): string {
  // Read at call time, not at module load. A token captured at import survives a
  // sign-out, which is the kind of bug that only shows up on someone else's
  // machine.
  if (typeof window === "undefined") return "";
  return window.localStorage.getItem("apiKey") ?? "";
}

/** Whether a key holds only the characters one is made of. A shortened or decorated one cannot even be sent in a header. */
export function typable(key: string): boolean {
  return /^[\x21-\x7e]*$/.test(key);
}

/**
 * What the page shows for a failed call: one sentence with the way forward. A refusal the server wrote as a sentence is shown as it is; a short technical
 * reason ("role viewer may not write:sync") is wrapped in words. A server fault is never shown, because its detail is the name of an exception.
 */
export function errorText(err: unknown, otherwise: string): string {
  if (!(err instanceof ApiError)) return otherwise;
  // COPY-OK: the dashboard already calls it an API key
  if (err.status === 401) return `That API key was not accepted (${err.message}). Sign out, then enter it again. If it is still refused, it may have expired or been turned off: ask your admin for a new one.`;
  if (err.status >= 500) return `The server could not answer (error ${err.status}). Try again in a moment.`;
  // already a whole sentence: wrapping it would double the brackets and full stops, and tell an admin to find a higher role
  if (/[.?!]$/.test(err.message)) return err.message;
  // a clash is told in the server's own words, made into a sentence where it sends none
  if (err.status === 409) return `${err.message.charAt(0).toUpperCase()}${err.message.slice(1).replace(/([^.?!])$/, "$1.")}`;
  // the server's words for a role are its own code names, which say nothing to the person
  if (err.status === 403 && /^role \S+ may not /.test(err.message)) return "This key may not do that. Use a key with a higher role.";
  if (err.status === 403) return `This key may not do that (${err.message}). Use a key with a higher role.`;
  // "Order 1005 is saved. ClickUp answered: ..." is our own sentences with a vendor's words last: only the full stop is missing
  if (err.status === 424 && /^[A-Z].*?\. /s.test(err.message)) return `${err.message}.`;
  return err.status ? `The request was refused (${err.message}).` : err.message;
}

/** One entry of the list FastAPI answers a 422 with, when a body or query does not fit its model (the server's own refusals are a sentence). */
type Invalid = { type?: string; loc?: unknown[]; msg?: string; ctx?: Record<string, unknown> };

/** A number with its own box: a refusal names that box, since "Their number" is the consent form's. */
const boxCalled =
  (name: string) =>
  (err: unknown): never => {
    if (!(err instanceof ApiError)) throw err;
    throw new ApiError(err.status, err.message.replace(/^Their number:/, `${name}:`), err.fields);
  };

/** What the boxes on screen call the fields of the server's models (app/api/sms.py and the rest). */
const FIELD_NAMES: Record<string, string> = {
  from_number: "From", to_number: "To", recipient: "Their number", number: "Sending number", time_zone: "Their time zone", text: "Text", key: "Send key",
  brand_id: "Brand short name", campaign_id: "Campaign short name", tax_id: "Tax id", use_case: "What it is for", opt_out_reply: "Answer to STOP", help_reply: "Answer to HELP",
  agency_key: "Agency key", publish_at: "Time", image_url: "Image address", reports_from: "Reports from month", stops_on: "Last day it works", access_token: "Access token",
  client_id: "Client ID", client_secret: "Client secret", refresh_token: "Refresh token",
};

const PHONE = "write the number with its country code, like +15551234567";
const SHORT_NAME = "use up to 64 letters, digits, dots or hyphens, with no spaces";
/** The form a box takes, for the ones the server checks with a pattern. */
const FORMS: Record<string, string> = {
  from_number: PHONE, to_number: PHONE, recipient: PHONE, number: PHONE, brand_id: SHORT_NAME, campaign_id: SHORT_NAME,
  reports_from: "write the month as year and month, like 2026-03", email: "write an email address, like name@example.com",
};

/** The field a refusal is about. */
function fieldOf({ loc }: Invalid): string {
  return String([...(loc ?? [])].reverse().find((part) => typeof part === "string" && part !== "body" && part !== "query") ?? "");
}

function problemOf(one: Invalid): string {
  const { type, msg, ctx } = one;
  const field = fieldOf(one);
  const words = field.replace(/_/g, " ");
  const name = FIELD_NAMES[field] ?? (words ? words.charAt(0).toUpperCase() + words.slice(1) : "The request");
  const characters = (n: unknown) => `${n} ${n === 1 ? "character" : "characters"}`;
  let problem = (msg ?? "it was not accepted").replace(/^Value error, /, "");
  if (type === "string_pattern_mismatch") problem = FORMS[field] ?? "it is not in the expected form";
  else if (type === "string_too_short") problem = `write at least ${characters(ctx?.min_length)}`;
  else if (type === "string_too_long") problem = `keep it to ${ctx?.max_length} characters or fewer`;
  else if (type === "missing") problem = "this is needed";
  else if (type === "enum" || type === "literal_error") problem = `choose ${ctx?.expected}`;
  return `${name}: ${problem.charAt(0).toLowerCase()}${problem.slice(1).replace(/\.$/, "")}.`;
}

/** The server's reason as words: a sentence as it is, a list of fields as one sentence for each. */
function reasonOf(detail: unknown): string {
  return Array.isArray(detail) ? detail.map((one) => problemOf(one as Invalid)).join(" ") : String(detail);
}

/** True when a change may have been made although the page did not hear so: no answer came, or the server failed after the request reached it. */
export function unanswered(err: unknown): boolean {
  return !(err instanceof ApiError) || err.status === 0 || err.status >= 500;
}

function request<T>(path: string, init?: RequestInit, read: (res: Response) => Promise<T> = (res) => res.json() as Promise<T>): Promise<T> {
  const method = init?.method ?? "GET";
  return method === "GET" ? ask(path, init, read) : once(token(), method, path, init?.body, () => ask(path, init, read));
}

async function ask<T>(path: string, init: RequestInit | undefined, read: (res: Response) => Promise<T>): Promise<T> {
  try {
    return await withTimeLimit((signal) => send<T>(path, signal, read, init));
  } catch (err) {
    if (err instanceof TookTooLong) throw new ApiError(0, "The server took too long to answer. Try again.");
    throw err;
  }
}

async function send<T>(path: string, signal: AbortSignal, read: (res: Response) => Promise<T>, init?: RequestInit): Promise<T> {
  // the browser would refuse to send such a key, which would read as a server that cannot be reached
  if (!typable(token().trim())) {
    if (path !== "/api/me") keyRefused();
    throw new ApiError(401, "it holds a character no key has");
  }
  const res = await fetch(`${BASE}${path}`, {
    ...init,
    signal,
    headers: {
      "Content-Type": "application/json",
      ...(token() ? { Authorization: `Bearer ${token()}` } : {}),
      ...(init?.headers ?? {}),
    },
    cache: "no-store",
  });

  if (!res.ok) {
    // Surface the server's own message where there is one. A generic "request
    // failed" turns a 403 that says exactly which permission is missing into a
    // support ticket.
    let detail = res.statusText;
    let fields: string[] = [];
    try {
      const body = await res.json();
      // a list names them one by one; the server's own sentence names them beside it
      if (Array.isArray(body?.detail)) fields = (body.detail as Invalid[]).map(fieldOf);
      else if (Array.isArray(body?.fields)) fields = (body.fields as unknown[]).map(String);
      if (body?.detail) detail = reasonOf(body.detail);
    } catch {
      /* a non-JSON error body is still an error, just a less useful one */
    }
    // not for the key check itself, which would then ask about its own answer for ever
    if (res.status === 401 && path !== "/api/me") keyRefused();
    throw new ApiError(res.status, detail, fields);
  }
  return await read(res);
}

/** The name the server gave a file, from its Content-Disposition, or `otherwise` when it gave none. */
function givenName(res: Response, otherwise: string): string {
  const found = /filename\*=UTF-8''([^;]+)/i.exec(res.headers.get("content-disposition") ?? "");
  try {
    return found ? decodeURIComponent(found[1]) : otherwise;
  } catch {
    return otherwise;
  }
}

export type StockProduct = { id: string; product_title: string; variant_title: string; sku: string | null; supplier: string | null; moq?: number | null; pack_size?: number | null; unit_cost_minor?: number | null; currency?: string | null };
export type StockSetupView = { suppliers: { name: string; lead_time_days: number }[]; products: StockProduct[] };
export type SupplierBody = { name: string; lead_time_days: number; products: string[]; moq?: number; pack_size?: number; unit_cost_minor?: number; currency?: string; remove_products?: string[]; clear?: ("moq" | "pack_size" | "unit_cost")[]; seen_lead_time_days?: number; seen_products?: string[] };

export const api = {
  stockSetup: () => request<StockSetupView>("/api/inventory/suppliers"),
  readStock: () => request<{ as_of: string; variants: number; store: string; not_read?: string[] }>("/api/inventory/stock", { method: "POST" }),
  clearSupplier: (products: string[]) => request<{ products: number }>("/api/inventory/suppliers/clear", { method: "POST", body: JSON.stringify({ products }) }),
  saveSupplier: (body: SupplierBody) => request<{ name: string; lead_time_days: number; products: number }>("/api/inventory/suppliers", { method: "POST", body: JSON.stringify(body) }),
  removeSupplier: (name: string) => request<{ name: string; products: number }>("/api/inventory/suppliers/remove", { method: "POST", body: JSON.stringify({ name }) }),
  /** `key` asks about a key that is not the one saved, without saving it. */
  me: (key?: string) =>
    request<{ role: string; account?: string; slug?: string; downloads?: boolean; reports_from?: string | null }>("/api/me", key ? { headers: { Authorization: `Bearer ${key}` } } : undefined),
  kpis: (days: number, connectionId?: string, month?: string) =>
    request<KpiResponse>(
      `/api/kpis?${month ? `month=${month}` : `days=${days}`}${connectionId ? `&connection_id=${connectionId}` : ""}`,
    ),
  connections: () => request<{ connections: Connection[] }>("/api/connections"),
  runs: (connectionId?: string) => request<{ runs: SyncRun[] }>(`/api/runs${connectionId ? `?connection_id=${connectionId}` : ""}`),
  signing: () => request<{ requests: SigningRow[] }>("/api/esign/requests"),
  createSigning: (body: NewSigning) => request<SigningRow>("/api/esign/requests", { method: "POST", body: JSON.stringify(body) }),
  certificate: (id: string) =>
    request<{ text: string; name: string }>(`/api/esign/requests/${id}/certificate?format=text`, undefined, async (res) => ({ text: await res.text(), name: givenName(res, `certificate-${id}.txt`) })),
  certificateData: (id: string) =>
    request<{ text: string; name: string }>(`/api/esign/requests/${id}/certificate?format=json`, undefined, async (res) => ({ text: await res.text(), name: givenName(res, `certificate-${id}.json`) })),
  signingDocument: (id: string) => request<Blob>(`/api/esign/requests/${id}/document`, undefined, (res) => res.blob()),
  withdrawSigning: (id: string) => request<{ status: string }>(`/api/esign/requests/${id}/withdraw`, { method: "POST" }),
  mailSchedule: () => request<MailScheduleState>("/api/reports/schedule"),
  deckStores: (month: string) => request<{ decks: { connection_id: string; name: string }[] }>(`/api/reports/monthly/${month}/stores`),
  // `seen` is the setting the page showed: saving over a newer one is refused
  saveMailSchedule: (body: MailSchedule & { seen: MailSchedule | null }) => request<MailSchedule>("/api/reports/schedule", { method: "POST", body: JSON.stringify(body) }),
  access: () => request<Access>("/api/access"),
  createKey: (label: string, role: string, limits?: KeyLimits) => request<{ key: string; label: string; role: string }>("/api/access/keys", { method: "POST", body: JSON.stringify({ label, role, ...limits }) }),
  revokeKey: (id: string) => request<{ revoked: boolean }>(`/api/access/keys/${id}/revoke`, { method: "POST" }),
  searchQueries: (like?: string) => request<SearchQueries>(like ? `/api/search?like=${encodeURIComponent(like)}` : "/api/search"),
  storeDeliveries: () => request<{ deliveries: StoreDelivery[] }>("/api/webhooks/deliveries"),
  social: (past?: number) => request<Social>(past ? `/api/social?past=${past}` : "/api/social"),
  changePost: (id: string, body: NewPost & { seen?: NewPost }) => request<{ id: string }>(`/api/social/posts/${encodeURIComponent(id)}`, { method: "POST", body: JSON.stringify(body) }),
  connectSocial: (body: { network: string; fields: Record<string, string> }) => request<{ account: string }>("/api/social/accounts", { method: "POST", body: JSON.stringify(body) }),
  removeSocial: (id: string) => request<{ removed: boolean }>(`/api/social/accounts/${encodeURIComponent(id)}/remove`, { method: "POST" }),
  queuePost: (body: NewPost) => request<{ id: string; already?: boolean; state?: SocialPost["state"] }>("/api/social/posts", { method: "POST", body: JSON.stringify(body) }),
  cancelPost: (id: string, seen?: NewPost) => request<{ state: string }>(`/api/social/posts/${encodeURIComponent(id)}/cancel`, { method: "POST", body: JSON.stringify({ seen }) }),
  texting: (find?: string, texts?: number, replies?: number) => {
    const asked = new URLSearchParams({ ...(find ? { find } : {}), ...(texts ? { texts: String(texts) } : {}), ...(replies ? { replies: String(replies) } : {}) }).toString();
    return request<Texting>(asked ? `/api/sms?${asked}` : "/api/sms");
  },
  recordStop: (recipient: string) =>
    request<{ recipient: string }>("/api/sms/opt-outs", { method: "POST", body: JSON.stringify({ recipient }) }).catch(boxCalled("Number that asked to stop")),
  eraseRecipient: (recipient: string) =>
    request<{ recipient: string; texts: number; replies: number; agreements: number }>("/api/sms/recipients/erase", { method: "POST", body: JSON.stringify({ recipient }) }).catch(
      boxCalled("Number to erase"),
    ),
  removeStop: (recipient: string) => request<{ recipient: string }>("/api/sms/opt-outs/remove", { method: "POST", body: JSON.stringify({ recipient }) }),
  removeOptIn: (body: { campaign_id: string; recipient: string }) => request<{ recipient: string }>("/api/sms/opt-ins/remove", { method: "POST", body: JSON.stringify(body) }),
  changeBrand: (id: string, body: { type: string; tax_id?: string; seen?: BrandWords }) => request<{ status: string }>(`/api/sms/brands/${encodeURIComponent(id)}`, { method: "POST", body: JSON.stringify(body) }),
  changeCampaign: (id: string, body: CampaignWords & { seen?: CampaignWords }) =>
    request<{ status: string }>(`/api/sms/campaigns/${encodeURIComponent(id)}`, { method: "POST", body: JSON.stringify(body) }),
  removeRegistration: (what: "brands" | "campaigns", id: string) => request<{ removed: string }>(`/api/sms/${what}/${encodeURIComponent(id)}/remove`, { method: "POST" }),
  unlinkNumber: (number: string) => request<{ removed: string }>("/api/sms/numbers/remove", { method: "POST", body: JSON.stringify({ number }) }),
  countSegments: (text: string) => request<{ segments: number; encoding: string }>("/api/sms/segments", { method: "POST", body: JSON.stringify({ text }) }),
  sendText: (body: { from_number: string; to_number: string; text: string; key: string }) =>
    request<{ state: string; segments: number; already?: boolean }>("/api/sms/messages", { method: "POST", body: JSON.stringify(body) }),
  recordOptIn: (body: { campaign_id: string; recipient: string; time_zone?: string }) => request<{ recipient: string; stopped?: boolean }>("/api/sms/opt-ins", { method: "POST", body: JSON.stringify(body) }),
  addBrand: (body: { brand_id: string; type: string; tax_id?: string }) => request<{ brand_id: string }>("/api/sms/brands", { method: "POST", body: JSON.stringify(body) }),
  addCampaign: (body: { campaign_id: string; brand_id: string; use_case: string; marketing: boolean; opt_out_reply: string; help_reply: string }) =>
    request<{ campaign_id: string }>("/api/sms/campaigns", { method: "POST", body: JSON.stringify(body) }),
  linkNumber: (body: { campaign_id: string; number: string }) => request<{ number: string }>("/api/sms/numbers", { method: "POST", body: JSON.stringify(body) }),
  ruleRegistration: (what: "brands" | "campaigns", id: string, status: string, agency_key: string) =>
    request<{ status: string }>(`/api/sms/${what}/${encodeURIComponent(id)}/status`, { method: "POST", body: JSON.stringify({ status, agency_key }) }),
  platforms: () => request<{ platforms: Platform[] }>("/api/platforms"),
  connectPlatform: (platform: string, credentials: Record<string, string>, name: string) =>
    request<{ account: string; notice?: string | null }>(`/api/platforms/${platform}/connections`, { method: "POST", body: JSON.stringify({ credentials, ...(name ? { name } : {}) }) }),
  replaceCredentials: (id: string, credentials: Record<string, string>, sameStore?: boolean) =>
    request<{ id: string; notice?: string | null }>(`/api/platforms/connections/${id}/credentials`, { method: "POST", body: JSON.stringify({ credentials, ...(sameStore ? { same_store: true } : {}) }) }),
  // `kept`: what the server says about the kind of sign in it saved
  connectStore: (shop: string, signIn: StoreSignIn, name: string) =>
    request<{ shop: string; kept?: string }>("/api/access/connections", { method: "POST", body: JSON.stringify({ shop, ...signIn, ...(name ? { name } : {}) }) }),
  replaceStoreToken: (id: string, signIn: StoreSignIn) => request<{ id: string; kept?: string }>(`/api/access/connections/${id}/token`, { method: "POST", body: JSON.stringify(signIn) }),
  disconnectStore: (id: string) => request<DisconnectedStore>(`/api/access/connections/${id}/disconnect`, { method: "POST" }),
  removeStore: (id: string) => request<DisconnectedStore>(`/api/access/connections/${id}/disconnect?remove_figures=true`, { method: "POST" }),
  addClient: (name: string, slug: string, agency_key: string) =>
    request<{ name: string; slug: string; key: string; portal_url: string | null }>("/api/access/clients", { method: "POST", body: JSON.stringify({ name, slug, agency_key }) }),
  newClientKey: (slug: string, agency_key: string) =>
    request<{ name: string; slug: string; key: string; portal_url: string | null }>("/api/access/clients/key", { method: "POST", body: JSON.stringify({ slug, agency_key }) }),
  testMail: () => request<{ sent_to: string }>("/api/reports/schedule/test", { method: "POST" }),
  downloadDeck: (month: string, connectionId?: string, fresh?: boolean) => {
    const asked = [connectionId ? `connection_id=${encodeURIComponent(connectionId)}` : "", fresh ? "fresh=true" : ""].filter(Boolean).join("&");
    return request<Blob>(`/api/reports/monthly/${month}/download${asked ? `?${asked}` : ""}`, undefined, (res) => res.blob());
  },
  resumeSync: (connectionId: string) => request<{ id: string; resumed: boolean }>(`/api/connections/${encodeURIComponent(connectionId)}/resume`, { method: "POST" }),
  syncNow: (connectionId: string, days: number) =>
    request<{ accepted: boolean; queued_at: string; limited_to_days?: number | null }>("/api/sync", {
      method: "POST",
      body: JSON.stringify({ connection_id: connectionId, days }),
    }),
  tools: () => request<{ tools: Tool[] }>("/api/tools"),
  connectTool: (tool: string, fields: Record<string, string>) => request<{ account: string }>(`/api/tools/${tool}`, { method: "POST", body: JSON.stringify({ fields }) }),
  disconnectTool: (tool: string) => request<{ disconnected: string }>(`/api/tools/${tool}/disconnect`, { method: "POST" }),
  shipments: (find?: string) => request<{ shipments: ShipmentRow[]; older?: boolean }>(find ? `/api/shipments?find=${encodeURIComponent(find)}` : "/api/shipments"),
  carriers: (find: string) => request<{ carriers: Carrier[]; total: number }>(`/api/shipments/carriers?find=${encodeURIComponent(find)}`),
  addShipment: (body: NewShipment) => request<{ order_id?: string; status: string; note?: string | null }>("/api/shipments", { method: "POST", body: JSON.stringify(body) }),
  removeShipment: (order_id: string) => request<{ removed: string }>("/api/shipments/remove", { method: "POST", body: JSON.stringify({ order_id }) }),
  receipts: (find?: string) => request<{ receipts: ReceiptRow[]; skipped: SkippedFile[]; older?: boolean }>(find ? `/api/receipts?find=${encodeURIComponent(find)}` : "/api/receipts"),
  editReceipt: (id: string, body: ReceiptEdit) => request<ReceiptRow>(`/api/receipts/${id}/edit`, { method: "POST", body: JSON.stringify(body) }),
  removeReceipt: (id: string) => request<{ removed: string }>(`/api/receipts/${id}/remove`, { method: "POST" }),
  dismissSkipped: (id: string) => request<{ dismissed: string }>(`/api/receipts/skipped/${id}/dismiss`, { method: "POST" }),
  reopenComment: (id: string) => request<CommentOutcome>(`/api/comments/${encodeURIComponent(id)}/reopen`, { method: "POST" }),
  unhideComment: (id: string) => request<CommentOutcome>(`/api/comments/${encodeURIComponent(id)}/unhide`, { method: "POST", body: JSON.stringify({ confirm: true }) }),
  addReceipt: (name: string, content_base64: string) => request<ReceiptRow & { already_read?: boolean }>("/api/receipts", { method: "POST", body: JSON.stringify({ name, content_base64 }) }),
  readInbox: () => request<{ read: number; unreadable?: number; already_read?: number; skipped: number; problem?: string }>("/api/receipts/inbox", { method: "POST" }),
  receiptFile: (id: string) => request<Blob>(`/api/receipts/${id}/file`, undefined, (res) => res.blob()),
  exportReceipts: () => request<{ receipts: ReceiptRow[] }>("/api/receipts/export"),
  confirmReceipt: (id: string, seen: Record<string, string>) => request<{ confirmed: string }>(`/api/receipts/${id}/confirm`, { method: "POST", body: JSON.stringify({ seen }) }),
  ads: () => request<AdsState>("/api/ads"),
  newAdPlan: (policy: AdPolicy, days: number, daily: boolean, was?: Record<string, number | boolean>) => request<AdPlan>("/api/ads/plans", { method: "POST", body: JSON.stringify({ policy, days, daily, was }) }),
  applyAdPlan: (id: string) => request<AdResult>(`/api/ads/plans/${id}/apply`, { method: "POST", body: JSON.stringify({ confirm: true }) }),
  createCampaign: (name: string, objective: string, spend_cap: number) =>
    request<{ campaign_id: string; created: boolean }>("/api/ads/campaigns", { method: "POST", body: JSON.stringify({ name, objective, spend_cap, confirm: true }) }),
  setAdStatus: (id: string, status: "PAUSED" | "ACTIVE") => request<AdResult>(`/api/ads/objects/${id}/status`, { method: "POST", body: JSON.stringify({ status, confirm: true }) }),
  setSpendCap: (id: string, amount: number) => request<AdResult>(`/api/ads/campaigns/${id}/spend-cap`, { method: "POST", body: JSON.stringify({ amount, confirm: true }) }),
  removeSpendCap: (id: string) => request<AdResult>(`/api/ads/campaigns/${id}/spend-cap`, { method: "POST", body: JSON.stringify({ remove: true, confirm: true }) }),
  comments: (all?: boolean) => request<CommentsState>(all ? "/api/comments?all=true" : "/api/comments"),
  saveCommentRules: (rules: CommentRules, auto: boolean, seen?: { rules: CommentRules; auto: boolean }) =>
    request<{ auto: boolean }>("/api/comments/rules", { method: "POST", body: JSON.stringify({ rules, auto, confirm: auto, ...(seen ? { seen } : {}) }) }),
  sweepComments: () => request<{ outcomes: Record<string, number> }>("/api/comments/sweep", { method: "POST" }),
  resolveComment: (id: string, action: "reply" | "hide" | "delete" | "leave", text: string | null) =>
    request<{ status?: string; detail?: string }>(`/api/comments/${encodeURIComponent(id)}/resolve`, { method: "POST", body: JSON.stringify({ action, text, confirm: true }) }),
  disputes: () => request<DisputeDesk>("/api/disputes"),
  readDisputes: (connection_id: string) => request<{ read: number; problem: string | null }>("/api/disputes/refresh", { method: "POST", body: JSON.stringify({ connection_id }) }),
  saveDisputeFacts: (connection_id: string, dispute_id: string, facts: Record<string, string | number>, was?: Record<string, string | number>) =>
    request<{ saved: boolean }>("/api/disputes/facts", { method: "POST", body: JSON.stringify({ connection_id, dispute_id, facts, was }) }),
};

/**
 * Money arrives as an integer in minor units with its currency beside it, and it
 * is formatted HERE and nowhere else.
 *
 * The integer never becomes a float anywhere in the system; this is the single
 * point where it becomes a string for a human, which is why a rounding decision
 * cannot leak back into a stored value.
 */
// Zero-decimal currencies exist. Dividing JPY by 100 invents a fractional yen.
// the same currencies as the plan's figures, so a cost typed here reads back as typed
const ZERO_DECIMAL = new Set(["JPY", "KRW", "VND", "CLP", "ISK", "XAF", "XOF", "BIF", "DJF", "GNF", "KMF", "MGA", "PYG", "RWF", "UGX", "VUV", "XPF"]);

/** An amount as a box takes it, "12.50" for 1250 US cents. */
export function amountText(minor: number, currency: string | null): string {
  return ZERO_DECIMAL.has(currency ?? "USD") ? String(minor) : (minor / 100).toFixed(2);
}

/** What a person typed as an amount of money, in minor units; null when it is not one. */
export function minorUnits(typed: string, currency: string | null): number | null {
  const match = /^\$?\s*(\d{1,9})(?:\.(\d{1,2}))?$/.exec(typed.trim().replace(/,(?=\d{3})/g, ""));
  if (!match || (match[2] && ZERO_DECIMAL.has(currency ?? "USD"))) return null;
  return ZERO_DECIMAL.has(currency ?? "USD") ? Number(match[1]) : Number(match[1]) * 100 + Number((match[2] ?? "").padEnd(2, "0"));
}

export function formatMoney(minor: number, currency: string | null): string {
  const code = currency ?? "USD";
  const zeroDecimal = ZERO_DECIMAL;
  const value = zeroDecimal.has(code) ? minor : minor / 100;
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: code,
    maximumFractionDigits: zeroDecimal.has(code) ? 0 : 2,
  }).format(value);
}

export function formatCount(n: number): string {
  return new Intl.NumberFormat("en-US").format(n);
}

/** Human-readable staleness. A dashboard that hides its own age implies live data. */
export function relativeAge(iso: string | null): string {
  if (!iso) return "never synced";
  const then = new Date(iso).getTime();
  const mins = Math.max(0, Math.round((Date.now() - then) / 60000));
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins} min ago`;
  const hours = Math.round(mins / 60);
  if (hours < 24) return `${hours} h ago`;
  return `${Math.round(hours / 24)} d ago`;
}
