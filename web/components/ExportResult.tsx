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
  const summary = lastExport?.summary;
  const note = !summary
    ? ""
    : summary.source === "ai"
      ? "Summary written by the model. Every figure matched the data."
      : `Summary from a plain template.${summary.fallbackReason ? ` ${summary.fallbackReason.charAt(0).toUpperCase()}${summary.fallbackReason.slice(1)}.` : ""}`;
  // a summary the model did not write is said with the file name: the note sits above the button, where Tab never passes it again
  const said = lastExport ? `Saved ${lastExport.filename}${summary && summary.source !== "ai" ? `. ${note}` : ""}` : "";
  useEffect(() => {
    if (said) announce(said);
  }, [lastExport, said]);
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
          {note ? <AlertDescription>{note}</AlertDescription> : undefined}
        </Alert>
      ) : null}
    </>
  );
}
