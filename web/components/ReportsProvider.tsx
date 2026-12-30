"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useReducer, useRef, useState, type ReactNode } from "react";
import type { ExportActionResult } from "@/lib/report/action-types";
import { saveFile } from "@/lib/report/download";
import type { Format } from "@/lib/report/input";
import { initialReportsState, isFormat, isKept, reportsReducer, type Attachment, type ReportsState } from "@/lib/report/reports-state";
import { keep, recall } from "@/lib/remember";
import { TookTooLong, withTimeLimit } from "@/lib/time-limit";

export type ExportActions = Record<Format, (raw: unknown, stop?: AbortSignal) => Promise<ExportActionResult>>;

export type ReportsContextValue = {
  state: ReportsState;
  /** True while an export request is in flight. */
  busy: boolean;
  setTenantKey: (key: string | null) => void;
  setMonth: (month: string) => void;
  /** Returns false, and changes nothing, for a format that is not csv, xlsx or pdf. */
  setFormat: (format: string) => boolean;
  setIncludeSummary: (value: boolean) => void;
  setAttachment: (attachment: Attachment | undefined) => void;
  setError: (message: string | undefined) => void;
  /** Runs the export for the state as it is now, saves the file, and records the outcome in `state`. */
  exportReport: () => Promise<void>;
  /** Gives up on the export in flight: no file is saved and the form is free again. */
  stopExport: () => void;
};

const REPORTS = "reports-form";

const ReportsContext = createContext<ReportsContextValue | null>(null);

function storedKey(): string | null {
  try {
    return window.localStorage.getItem("apiKey") || null;
  } catch {
    return null;
  }
}

type ProviderProps = {
  children: ReactNode;
  /** One call to the server per format. Passed in, so a test can hand in a fake. */
  actions: ExportActions;
  /** What happens to the file the action returned; the browser download by default. */
  save?: (base64: string, filename: string, mimeType: string) => void;
  /** The clock that picks the default month (last month). */
  now?: Date;
};

/** Holds what the Reports page components share: the key, the month, the format, the summary switch, the attachment and the last export. */
export function ReportsProvider({ children, actions, save = saveFile, now }: ProviderProps) {
  const [state, dispatch] = useReducer(reportsReducer, now, initialReportsState);
  // The newest state for exportReport, which runs from an event handler after the last render.
  const latest = useRef(state);
  latest.current = state;
  // Which export is current. A stopped one that answers late is ignored.
  const run = useRef(0);
  // Its request, which Stop gives up.
  const stopper = useRef<AbortController | null>(null);
  const [restored, setRestored] = useState(false);

  // The form as it was before a reload, or before a trip to another page. Saving starts only once that is read back.
  useEffect(() => {
    const saved = recall(REPORTS, isKept);
    if (saved) dispatch({ type: "restore", saved });
    setRestored(true);
  }, []);
  const { month, format, includeSummary, attachment, attachmentOf } = state;
  useEffect(() => {
    if (restored) keep(REPORTS, { month, format, includeSummary, attachment, attachmentOf });
  }, [restored, month, format, includeSummary, attachment, attachmentOf]);

  // localStorage does not exist on the server, so the key is read after mount, and again when another tab changes it.
  useEffect(() => {
    dispatch({ type: "tenantKey", key: storedKey() });
    const onStorage = (e: StorageEvent) => {
      if (e.key === null || e.key === "apiKey") dispatch({ type: "tenantKey", key: storedKey() });
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, []);

  // another key, or a sign out: the export under way was the old account's, so no file of it is saved
  const keyNow = useRef(state.tenantKey);
  useEffect(() => {
    if (keyNow.current === state.tenantKey) return;
    keyNow.current = state.tenantKey;
    run.current++;
    stopper.current?.abort();
  }, [state.tenantKey]);

  const setFormat = useCallback((format: string) => {
    dispatch({ type: "format", format });
    return isFormat(format);
  }, []);

  const exportReport = useCallback(async () => {
    const s = latest.current;
    if (s.exportStatus === "exporting") return;
    if (!s.tenantKey) {
      dispatch({ type: "exportFailed", message: "Add your key above first." });
      return;
    }
    dispatch({ type: "exportStarted" });
    const mine = ++run.current;
    try {
      const request = {
        format: s.format,
        month: s.month,
        includeSummary: s.includeSummary,
        ...(s.attachment ? { attachment: s.attachment } : {}),
        apiKey: s.tenantKey,
      };
      const stop = new AbortController();
      stopper.current = stop;
      const result = await withTimeLimit(() => actions[s.format](request, stop.signal));
      if (mine !== run.current) return;
      if (!result.ok) {
        dispatch({ type: "exportFailed", message: result.message });
        return;
      }
      save(result.base64, result.filename, result.mimeType);
      dispatch({ type: "exportSaved", saved: { filename: result.filename, ...(result.summary ? { summary: result.summary } : {}) } });
    } catch (err) {
      if (mine !== run.current) return;
      dispatch({ type: "exportFailed", message: err instanceof TookTooLong ? "The export took too long. Try again." : "Could not reach the server. Try again." });
    }
  }, [actions, save]);

  const stopExport = useCallback(() => {
    if (latest.current.exportStatus !== "exporting") return;
    run.current++;
    stopper.current?.abort();
    dispatch({ type: "exportStopped" });
  }, []);

  const value = useMemo<ReportsContextValue>(
    () => ({
      state,
      busy: state.exportStatus === "exporting",
      setTenantKey: (key) => dispatch({ type: "tenantKey", key }),
      setMonth: (month) => dispatch({ type: "month", month }),
      setFormat,
      setIncludeSummary: (v) => dispatch({ type: "includeSummary", value: v }),
      setAttachment: (attachment) => dispatch({ type: "attachment", attachment }),
      setError: (message) => dispatch({ type: "error", message }),
      exportReport,
      stopExport,
    }),
    [state, setFormat, exportReport, stopExport],
  );

  return <ReportsContext.Provider value={value}>{children}</ReportsContext.Provider>;
}

/** The Reports page state and its setters. Throws outside a ReportsProvider, so a misplaced component fails loudly. */
export function useReports(): ReportsContextValue {
  const ctx = useContext(ReportsContext);
  if (ctx === null) throw new Error("useReports must be used inside a <ReportsProvider>.");
  return ctx;
}
