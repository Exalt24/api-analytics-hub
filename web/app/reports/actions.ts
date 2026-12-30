/** What the Reports page asks the server to do (lib/server/calls.ts). `stop` gives a report up when the person presses Stop. */
import { call } from "@/lib/call";
import type { ExportActionResult, UploadActionResult } from "@/lib/report/action-types";

export const exportCsvAction = (raw: unknown, stop?: AbortSignal) => call<ExportActionResult>("exportCsv", raw, stop);
export const exportXlsxAction = (raw: unknown, stop?: AbortSignal) => call<ExportActionResult>("exportXlsx", raw, stop);
export const exportPdfAction = (raw: unknown, stop?: AbortSignal) => call<ExportActionResult>("exportPdf", raw, stop);
export const createUploadUrlAction = (raw: unknown, stop?: AbortSignal) => call<UploadActionResult>("createUploadUrl", raw, stop);
