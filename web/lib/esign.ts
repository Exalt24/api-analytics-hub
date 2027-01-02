/**
 * The portal's side of e-signatures: list, open, sign, decline and fetch a document through the backend's routes (app/api/esign.py).
 *
 * THE BACKEND DECIDES, THIS FILE ONLY CARRIES. Every call sends the portal key as a bearer token and nothing about a tenant: the backend takes the tenant from the key, filters
 * in Postgres under forced row level security, and answers a missing request and another tenant's request with the same 404. The portal page has already checked that the key
 * belongs to the host's tenant (`authorizePortal`), so a key for another portal never gets this far.
 *
 * WHAT THE BACKEND RECORDS ABOUT THE SIGNER comes from here: the browser's user agent and address are forwarded as `User-Agent` and `X-Forwarded-For`, because the backend sees
 * this server and not the browser. The backend hashes them with a keyed hash before storing and trusts the forwarded address only when ESIGN_TRUST_FORWARDED=1.
 */

import { utcStamp } from "@/lib/messages";

/** A request id as the backend makes them. Anything else is refused before a URL is built, so an id cannot add a path segment or a query. */
const REQUEST_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function isRequestId(value: string): boolean {
  return REQUEST_ID.test(value);
}

export function esignBase(): string {
  return (process.env.ESIGN_API_BASE ?? process.env.NEXT_PUBLIC_API_BASE ?? "http://127.0.0.1:8000").replace(/\/+$/, "");
}

export type SigningSummary = {
  id: string;
  document_name: string;
  document_sha256: string;
  signer_name: string;
  status: "pending" | "signed" | "declined" | "expired" | "withdrawn";
  created_at: string;
  expires_at: string;
  signer_email?: string;
  signed_at?: string | null;
  declined_at?: string | null;
  decline_reason?: string | null;
  withdrawn_at?: string | null;
  /** The address of the sign page on the client's portal, or null when the portals are not set up. The hub sends no email. */
  client_link?: string | null;
};

export type SigningRequest = SigningSummary & {
  document_bytes: number;
  signer_email: string;
  consent_version: string;
  consent_text: string;
  signature: { id: string; signed_at: string; signature_hash: string; signer_name_typed: string } | null;
};

export type SignForm = { typedName: string; consent: boolean; consentVersion: string; documentSha256: string };

export type Caller = { userAgent: string | null; forwardedFor: string | null };

export type Fetch = typeof fetch;

export type Result<T> = { ok: true; value: T } | { ok: false; status: number; message: string };

export type SignOutcome = { requestId: string; signatureId: string; signedAt: string; signatureHash: string; replayed: boolean };

/** What the person is told for each refusal. The 422 text of the backend is kept: it says what to fix without naming anyone's data. */
export function refusalMessage(status: number, detail: string | undefined): string {
  switch (status) {
    case 401:
    case 403:
      return "That key does not open this request.";
    case 404:
      return "That signing request was not found.";
    case 409:
      if (detail && /withdrew/i.test(detail)) return "The sender withdrew this request.";
      return detail && /already signed/i.test(detail) ? "This request is already signed." : "This request cannot be signed as it stands. Reload the page and read it again.";
    case 410:
      return "This request has expired.";
    case 422:
      return detail && detail.length < 200 ? detail : "The form is not complete.";
    default:
      return "The signing service could not be reached. Try again in a moment.";
  }
}

type Status = SigningRequest["status"];

/** The state of a request in words for the client: the stored code word is never shown. */
export const SIGN_STATUS_TEXT: Record<Status, string> = { pending: "Waiting for your signature", signed: "Signed", declined: "Declined", expired: "Expired", withdrawn: "Withdrawn" };
type Code = "name_missing" | "name_long" | "consent_missing" | "name_mismatch" | "stale" | "incomplete" | "changed" | "unreachable" | "key" | "signed" | "expired" | "withdrawn" | "no_files";

/**
 * The sign page takes a code in its address and never words: the sentence is chosen here, and only for a request whose status it can be true of. So a link somebody
 * made cannot put its own text on a client's portal, or say "signed" over a request that is still waiting.
 */
const SIGN_ERRORS: Record<Code, { text: string; on: Status[] }> = {
  name_missing: { text: "Type your full name to sign.", on: ["pending"] },
  name_long: { text: "Type your name only, up to 200 characters.", on: ["pending"] },
  consent_missing: { text: "Tick the box to agree before you sign.", on: ["pending"] },
  name_mismatch: { text: "The typed name is not the signer's name.", on: ["pending"] },
  stale: { text: "The page is out of date. Reload it and try again.", on: ["pending"] },
  incomplete: { text: "The form is not complete.", on: ["pending"] },
  changed: { text: refusalMessage(409, undefined), on: ["pending", "declined"] },
  withdrawn: { text: "The sender withdrew this request.", on: ["withdrawn"] },
  unreachable: { text: refusalMessage(0, undefined), on: ["pending"] },
  key: { text: refusalMessage(401, undefined), on: ["pending"] },
  signed: { text: "This request is already signed.", on: ["signed"] },
  expired: { text: refusalMessage(410, undefined), on: ["expired"] },
  no_files: { text: "Downloads are off for this key, so it cannot sign. Ask your agency for a key that can.", on: ["pending"] },
};

const SIGN_DONE: Record<string, { text: string; on: Status[] }> = {
  signed: { text: "Signed. Your signature is recorded against the document fingerprint below.", on: ["signed"] },
  again: { text: "This request was already signed with those details. Nothing was added.", on: ["signed"] },
  declined: { text: "You declined this request.", on: ["declined"] },
};

/** What the backend says for the form's own rules (app/esign/service.py), and the words of this file, each to its code. */
const BACKEND_WORDS: Record<string, Code> = {
  "tick the consent box to sign": "consent_missing",
  "type your full name to sign": "name_missing",
  "the typed name is not the signer's name": "name_mismatch",
};

export function signErrorCode(status: number, message: string): Code {
  const byBackend = Object.hasOwn(BACKEND_WORDS, message) ? BACKEND_WORDS[message] : undefined;
  if (byBackend) return byBackend;
  const same = (Object.keys(SIGN_ERRORS) as Code[]).find((code) => SIGN_ERRORS[code].text === message);
  if (same) return same;
  if (status === 403 && message.startsWith("Downloads are off")) return "no_files";
  return status === 422 ? "incomplete" : "unreachable";
}

function pick(table: Record<string, { text: string; on: Status[] }>, code: unknown, status: Status): string | undefined {
  if (typeof code !== "string" || !Object.hasOwn(table, code)) return undefined;
  return table[code].on.includes(status) ? table[code].text : undefined;
}

export const signErrorText = (code: unknown, status: Status) => pick(SIGN_ERRORS, code, status);
export const signDoneText = (code: unknown, status: Status) => pick(SIGN_DONE, code, status);

/** The box a refusal is about, so the page can put the person back in it. */
export function signErrorField(code: unknown): "name" | "consent" | null {
  if (code === "name_missing" || code === "name_long" || code === "name_mismatch") return "name";
  return code === "consent_missing" ? "consent" : null;
}

type Dated = Pick<SigningSummary, "status" | "expires_at" | "signed_at" | "declined_at" | "withdrawn_at" | "decline_reason">;

/** What became of a request and when: "Due ...", "Signed ...", "Declined ...". Empty when the date is not known. */
export function signingOutcome(r: Dated, stamp: (iso: string) => string = utcStamp): string {
  if (r.status === "pending") return `Due ${stamp(r.expires_at)}.`;
  if (r.status === "expired") return `Expired ${stamp(r.expires_at)}.`;
  const [word, at] = r.status === "signed" ? ["Signed", r.signed_at] : r.status === "declined" ? ["Declined", r.declined_at] : ["Withdrawn", r.withdrawn_at];
  const why = r.status === "declined" && r.decline_reason ? ` Reason given: ${r.decline_reason}` : "";
  return at ? `${word} ${stamp(at)}.${why}` : why.trim();
}

/** A name two documents share is numbered by the order they were sent in, so that a document keeps its number once it is signed. */
export function namedDocument(r: Pick<SigningSummary, "id" | "document_name">, all: readonly Pick<SigningSummary, "id" | "document_name" | "created_at">[]): string {
  const same = all.filter((other) => other.document_name === r.document_name).sort((a, b) => a.created_at.localeCompare(b.created_at) || a.id.localeCompare(b.id));
  const at = same.findIndex((other) => other.id === r.id);
  return same.length < 2 || at < 0 ? r.document_name : `${r.document_name} (${at + 1} of ${same.length})`;
}

/** When a request was sent and what became of it, for a list. */
export function signingDates(r: Dated & Pick<SigningSummary, "created_at">, stamp: (iso: string) => string = utcStamp): string {
  return [`Sent ${stamp(r.created_at)}.`, signingOutcome(r, stamp)].filter(Boolean).join(" ");
}

/** Where the sign-in form may send a person afterwards: one of this portal's own sign pages, or nowhere. */
export function signInNext(value: unknown): string | null {
  return typeof value === "string" && value.startsWith("/sign/") && isRequestId(value.slice("/sign/".length)) ? value : null;
}

/** The longest reason for declining that is sent on. */
export const REASON_MAX = 500;

/**
 * What was typed into an answer that did not go through, so the person corrects it or sends it again instead of starting over. `reason` is
 * there for a decline. `unsent` marks one the signing service never took: it is put back on any later visit, since "Try again" and Back carry
 * no error in the address.
 */
export type SignDraft = { name: string; agreed: boolean; reason?: string; unsent?: boolean };

/** A refused draft lasts two minutes, an unsent one long enough to outlast a short outage. Only this request's pages are sent it. */
export const SIGN_DRAFT_COOKIE = "sign_draft";

/** A browser drops a cookie over about 4 KB, and percent encoding takes nine characters for one of Chinese, so a long one is packed as base64. */
const PACKED = "b64.";

export function signDraftCookie(id: string, draft: SignDraft | null): string {
  let value = "";
  if (draft) {
    const json = JSON.stringify({ ...draft, name: draft.name.slice(0, TYPED_NAME_MAX) });
    value = encodeURIComponent(json);
    if (value.length > 3500) value = PACKED + Buffer.from(json, "utf8").toString("base64url");
  }
  const secure = process.env.NODE_ENV === "production" ? "; Secure" : "";
  const seconds = !draft ? 0 : draft.unsent ? 900 : 120;
  // COPY-OK: a Set-Cookie header, not screen text
  return `${SIGN_DRAFT_COOKIE}=${value}; Path=/sign/${id}; Max-Age=${seconds}; HttpOnly; SameSite=Lax${secure}`;
}

export function readSignDraft(value: string | undefined): SignDraft | undefined {
  try {
    const json = value?.startsWith(PACKED) ? Buffer.from(value.slice(PACKED.length), "base64url").toString("utf8") : (value ?? "");
    const draft: unknown = JSON.parse(json);
    if (draft && typeof draft === "object" && "name" in draft && typeof draft.name === "string") {
      return {
        name: draft.name.slice(0, TYPED_NAME_MAX),
        agreed: "agreed" in draft && draft.agreed === true,
        ...("reason" in draft && typeof draft.reason === "string" ? { reason: draft.reason.slice(0, REASON_MAX) } : {}),
        ...("unsent" in draft && draft.unsent === true ? { unsent: true } : {}),
      };
    }
  } catch {
    /* no draft, or a cookie somebody wrote by hand */
  }
  return undefined;
}

/** The longest typed name and the largest sign form the portal reads. */
export const TYPED_NAME_MAX = 200;
export const SIGN_FORM_MAX_BYTES = 10_000;

/** Read the sign form. The name and the tick are checked here only to save a trip; the backend checks them again and is the one that counts. */
export function readSignForm(data: FormData): { ok: true; form: SignForm } | { ok: false; message: string } {
  const typedName = String(data.get("typed_name") ?? "").trim();
  if (!typedName) return { ok: false, message: "Type your full name to sign." };
  if (typedName.length > TYPED_NAME_MAX) return { ok: false, message: `Type your name only, up to ${TYPED_NAME_MAX} characters.` };
  if (data.get("consent") !== "on") return { ok: false, message: "Tick the box to agree before you sign." };
  const consentVersion = String(data.get("consent_version") ?? "");
  const documentSha256 = String(data.get("document_sha256") ?? "");
  if (!consentVersion || !documentSha256) return { ok: false, message: "The page is out of date. Reload it and try again." };
  return { ok: true, form: { typedName, consent: true, consentVersion, documentSha256 } };
}

function headers(key: string, caller?: Caller): Record<string, string> {
  const out: Record<string, string> = { Authorization: `Bearer ${key}` };
  if (caller?.userAgent) out["User-Agent"] = caller.userAgent;
  if (caller?.forwardedFor) out["X-Forwarded-For"] = caller.forwardedFor;
  return out;
}

async function detailOf(res: Response): Promise<string | undefined> {
  try {
    const body: unknown = await res.json();
    if (body && typeof body === "object" && "detail" in body && typeof body.detail === "string") return body.detail;
  } catch {
    /* a body that is not JSON has no detail to show */
  }
  return undefined;
}

/** How long the signing service has to answer before a page stops waiting for it. */
const timeLimit = () => Number(process.env.ESIGN_TIMEOUT_MS) || 20_000;

async function send<T>(fetchImpl: Fetch, url: string, init: RequestInit, parse: (body: unknown) => T): Promise<Result<T>> {
  let res: Response;
  try {
    // the limit covers the body too: an answer that starts and then stops is also no answer
    res = await fetchImpl(url, { ...init, cache: "no-store", signal: AbortSignal.timeout(timeLimit()) });
    if (res.ok) return { ok: true, value: parse(await res.json()) };
  } catch {
    return { ok: false, status: 0, message: refusalMessage(0, undefined) };
  }
  return { ok: false, status: res.status, message: refusalMessage(res.status, await detailOf(res)) };
}

export function listSigningRequests(key: string, fetchImpl: Fetch = fetch): Promise<Result<SigningSummary[]>> {
  return send(fetchImpl, `${esignBase()}/api/esign/requests`, { headers: headers(key) }, (b) => (b as { requests: SigningSummary[] }).requests);
}

/** Opening a request writes a 'viewed' row in the audit log, so the page calls this once for each load and not in a loop. */
export function openSigningRequest(key: string, id: string, caller: Caller, fetchImpl: Fetch = fetch): Promise<Result<SigningRequest>> {
  if (!isRequestId(id)) return Promise.resolve({ ok: false, status: 404, message: refusalMessage(404, undefined) });
  return send(fetchImpl, `${esignBase()}/api/esign/requests/${id}`, { headers: headers(key, caller) }, (b) => b as SigningRequest);
}

export function signRequest(key: string, id: string, form: SignForm, caller: Caller, fetchImpl: Fetch = fetch): Promise<Result<SignOutcome>> {
  if (!isRequestId(id)) return Promise.resolve({ ok: false, status: 404, message: refusalMessage(404, undefined) });
  const body = JSON.stringify({
    typed_name: form.typedName,
    consent: form.consent,
    consent_version: form.consentVersion,
    document_sha256: form.documentSha256,
  });
  return send(
    fetchImpl,
    `${esignBase()}/api/esign/requests/${id}/sign`,
    { method: "POST", headers: { ...headers(key, caller), "Content-Type": "application/json" }, body },
    (b) => {
      const r = b as { request_id: string; signature_id: string; signed_at: string; signature_hash: string; replayed: boolean };
      return { requestId: r.request_id, signatureId: r.signature_id, signedAt: r.signed_at, signatureHash: r.signature_hash, replayed: r.replayed };
    },
  );
}

export function declineRequest(key: string, id: string, caller: Caller, fetchImpl: Fetch = fetch, reason = ""): Promise<Result<string>> {
  if (!isRequestId(id)) return Promise.resolve({ ok: false, status: 404, message: refusalMessage(404, undefined) });
  const why = reason ? { headers: { ...headers(key, caller), "Content-Type": "application/json" }, body: JSON.stringify({ reason }) } : { headers: headers(key, caller) };
  return send(fetchImpl, `${esignBase()}/api/esign/requests/${id}/decline`, { method: "POST", ...why }, (b) => (b as { status: string }).status);
}

/** A file from the backend, or why there is none: the status it gave, and 0 when it gave no answer. */
export type Fetched = { ok: true; res: Response } | { ok: false; status: number };

async function fetchFile(key: string, id: string, path: string, fetchImpl: Fetch): Promise<Fetched> {
  if (!isRequestId(id)) return { ok: false, status: 404 };
  // the limit is on the answer starting; a large file then streams at the browser's own pace
  const stop = new AbortController();
  const timer = setTimeout(() => stop.abort(), timeLimit());
  try {
    const res = await fetchImpl(`${esignBase()}/api/esign/requests/${id}/${path}`, { headers: headers(key), cache: "no-store", signal: stop.signal });
    return res.ok ? { ok: true, res } : { ok: false, status: res.status };
  } catch {
    return { ok: false, status: 0 };
  } finally {
    clearTimeout(timer);
  }
}

/** The document, streamed back to the browser by the portal's route so the key never leaves the server. */
export function fetchDocument(key: string, id: string, fetchImpl: Fetch = fetch): Promise<Fetched> {
  return fetchFile(key, id, "document", fetchImpl);
}

/** A PDF starts with these bytes, whatever its name says. */
export function isPdf(bytes: Uint8Array): boolean {
  return new TextDecoder("latin1").decode(bytes.subarray(0, 5)) === "%PDF-";
}

/** The most of a text document put on the sign page, in characters. */
export const PREVIEW_MAX = 200_000;

export type Preview = { kind: "pdf" } | { kind: "text"; text: string; cut: boolean } | { kind: "other" } | { kind: "unavailable" };

/** What of the document can be read on the sign page: a PDF in the browser's own viewer, plain text as text, anything else only as a download. */
export function previewOf(bytes: Uint8Array): Preview {
  if (isPdf(bytes)) return { kind: "pdf" };
  try {
    const text = new TextDecoder("utf-8", { fatal: true }).decode(bytes);
    if (!text.includes("\u0000")) return { kind: "text", text: text.slice(0, PREVIEW_MAX), cut: text.length > PREVIEW_MAX };
  } catch {
    /* not text */
  }
  return { kind: "other" };
}

/** Who sent the request, as the client knows them. The server's owner names themselves in AGENCY_NAME. */
export function senderName(): string {
  return process.env.AGENCY_NAME?.trim() || "your agency";
}

/** The completion certificate of a signed request, as text to read or as the data `python -m app.esign.certificate verify` checks. */
export function fetchCertificate(key: string, id: string, format: "text" | "json", fetchImpl: Fetch = fetch): Promise<Fetched> {
  return fetchFile(key, id, `certificate?format=${format}`, fetchImpl);
}

/** A 303 to a path on the same host. The address is relative, so the browser follows it on the portal's own host. */
export function seeOther(path: string): Response {
  return new Response(null, { status: 303, headers: { Location: path.startsWith("/") && !path.startsWith("//") ? path : "/" } });
}

/** A post is from this site when its Origin names the host it was sent to. A request with no Origin header (not a browser form post) is let through to the key check. */
export function isSameOrigin(origin: string | null, host: string | null): boolean {
  if (origin === null) return true;
  if (!host) return false;
  try {
    return new URL(origin).host.toLowerCase() === host.toLowerCase();
  } catch {
    return false;
  }
}
