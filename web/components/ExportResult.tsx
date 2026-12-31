"use client";

import { useEffect } from "react";
import { useReports } from "@/components/ReportsProvider";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { announce } from "@/lib/announce";
import { withFix } from "@/lib/messages";

/** The error, the "Saved" alert and the note after a stop, read from the Reports context, so any component can cause them. */
export function ExportResult() {
  const { state } = useReports();
  const { error, lastExport, stopped } = state;
  useEffect(() => {
    if (stopped) announce("Export stopped. No file was saved.");
  }, [stopped]);
  useEffect(() => {
    if (lastExport) announce(`Saved ${lastExport.filename}`);
  }, [lastExport]);
  return (
    <>
      {error ? (
        <Alert variant="destructive">
          <AlertTitle>Could not export</AlertTitle>
          <AlertDescription>{withFix(error)}</AlertDescription>
        </Alert>
      ) : null}

      {stopped ? (
        <Alert>
          <AlertTitle>Export stopped</AlertTitle>
          <AlertDescription>No file was saved. Press Export report to run it again.</AlertDescription>
        </Alert>
      ) : null}

      {lastExport ? (
        <Alert>
          <AlertTitle>Saved {lastExport.filename}</AlertTitle>
          {lastExport.summary ? (
            <AlertDescription>
              {lastExport.summary.source === "ai"
                ? "Summary written by the model. Every figure matched the data."
                : `Summary from a plain template.${lastExport.summary.fallbackReason ? ` ${lastExport.summary.fallbackReason.charAt(0).toUpperCase()}${lastExport.summary.fallbackReason.slice(1)}.` : ""}`}
            </AlertDescription>
          ) : undefined}
        </Alert>
      ) : null}
    </>
  );
}
