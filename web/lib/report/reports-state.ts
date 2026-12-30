/**
 * The state the Reports page shares, as a plain reducer with no React in it, so the rules can be
 * tested on their own. `components/ReportsProvider.tsx` puts this reducer in a React Context.
 *
 * "Tenant" here is the API key: the dashboard has no tenant picker, the key resolves to the tenant
 * on the server (lib/server/auth.ts), so the key is what the visitor selects.
 */
import { FORMATS, type ExportForm, type Format } from "@/lib/report/input";

export type ExportStatus = "idle" | "exporting" | "saved" | "failed";
export type SavedExport = { filename: string; summary?: { source: "ai" | "template"; fallbackReason?: string } };
export type Attachment = NonNullable<ExportForm["attachment"]>;

export type ReportsState = {
  /** The API key that picks the tenant; null when none is stored. */
  tenantKey: string | null;
  /** YYYY-MM as typed; the Zod schema judges it at submit, so a half typed month is allowed here. */
  month: string;
  format: Format;
  includeSummary: boolean;
  attachment?: Attachment;
  /** A mark of the key the document was uploaded under. The key itself is not kept. */
  attachmentOf?: string;
  exportStatus: ExportStatus;
  /** The last export that was saved; cleared when a new export starts. */
  lastExport?: SavedExport;
  error?: string;
  /** True after the person gave up on an export, until the next one starts. */
  stopped?: boolean;
};

export type ReportsAction =
  | { type: "tenantKey"; key: string | null }
  | { type: "month"; month: string }
  | { type: "format"; format: string }
  | { type: "includeSummary"; value: boolean }
  | { type: "attachment"; attachment: Attachment | undefined }
  | { type: "error"; message: string | undefined }
  | { type: "exportStarted" }
  | { type: "exportSaved"; saved: SavedExport }
  | { type: "exportFailed"; message: string }
  | { type: "exportStopped" }
  | { type: "restore"; saved: Kept };

/** What the form keeps across a reload or a trip to another page. */
export type Kept = Pick<ReportsState, "month" | "format" | "includeSummary" | "attachment" | "attachmentOf">;

/** A short mark that tells one key from another without keeping it: a sign out is meant to leave no key behind. */
export function keyMark(key: string | null): string {
  let a = 0x811c9dc5;
  let b = 0x01000193;
  for (const c of key ?? "") {
    a = Math.imul(a ^ c.charCodeAt(0), 0x01000193) >>> 0;
    b = Math.imul(b ^ c.charCodeAt(0), 0x85ebca6b) >>> 0;
  }
  return key ? `${a.toString(36)}.${b.toString(36)}` : "";
}

export function isKept(value: unknown): value is Kept {
  const v = value as Kept;
  return (
    typeof v === "object" &&
    v !== null &&
    typeof v.month === "string" &&
    typeof v.format === "string" &&
    isFormat(v.format) &&
    typeof v.includeSummary === "boolean" &&
    (v.attachment === undefined || (typeof v.attachment.objectKey === "string" && typeof v.attachment.filename === "string"))
  );
}

export function isFormat(value: string): value is Format {
  return (FORMATS as readonly string[]).includes(value);
}

/** The month before this one, as YYYY-MM, in UTC (the server reads months the same way). */
export function lastMonth(now: Date = new Date()): string {
  const d = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth() - 1, 1));
  return `${d.getUTCFullYear()}-${String(d.getUTCMonth() + 1).padStart(2, "0")}`;
}

export function initialReportsState(now: Date = new Date()): ReportsState {
  return { tenantKey: null, month: lastMonth(now), format: "csv", includeSummary: false, exportStatus: "idle" };
}

/** A refused export is about the month and format it was asked with: once either changes, its sentence would be said of another. */
function withoutRefusal(state: ReportsState): ReportsState {
  if (state.exportStatus !== "failed") return state;
  const { error: _old, ...rest } = state;
  return { ...rest, exportStatus: "idle" };
}

export function reportsReducer(state: ReportsState, action: ReportsAction): ReportsState {
  switch (action.type) {
    case "tenantKey": {
      // A document belongs to the account of the key that uploaded it, so another key, or a sign out, lets it go, whichever page that happened on.
      const { attachment, attachmentOf, ...others } = state;
      const kept = attachment && attachmentOf === keyMark(action.key) ? { ...others, attachment, attachmentOf } : others;
      if (state.tenantKey === null || action.key === state.tenantKey) return { ...kept, tenantKey: action.key };
      const { lastExport: _l, error: _e, stopped: _s, ...rest } = kept;
      return { ...rest, tenantKey: action.key, exportStatus: "idle" };
    }
    case "restore":
      return { ...state, ...action.saved };
    case "month":
      return { ...withoutRefusal(state), month: action.month };
    case "format":
      // A format outside csv, xlsx and pdf is refused: the state stays as it was, same object.
      return isFormat(action.format) ? { ...withoutRefusal(state), format: action.format } : state;
    case "includeSummary":
      return { ...state, includeSummary: action.value };
    case "attachment": {
      const { attachment: _old, attachmentOf: _of, ...rest } = state;
      return action.attachment ? { ...rest, attachment: action.attachment, attachmentOf: keyMark(state.tenantKey) } : rest;
    }
    case "error": {
      const { error: _old, ...rest } = state;
      return action.message === undefined ? rest : { ...rest, error: action.message };
    }
    case "exportStarted": {
      const { error: _e, lastExport: _l, stopped: _s, ...rest } = state;
      return { ...rest, exportStatus: "exporting" };
    }
    case "exportSaved": {
      const { error: _e, ...rest } = state;
      return { ...rest, exportStatus: "saved", lastExport: action.saved };
    }
    case "exportFailed": {
      const { lastExport: _l, ...rest } = state;
      return { ...rest, exportStatus: "failed", error: action.message };
    }
    case "exportStopped": {
      const { error: _e, lastExport: _l, ...rest } = state;
      return { ...rest, exportStatus: "idle", stopped: true };
    }
  }
}
