"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Controller, useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { createUploadUrlAction } from "@/app/reports/actions";
import { useOnePress } from "@/components/OnePress";
import { ExportResult } from "@/components/ExportResult";
import { useReports } from "@/components/ReportsProvider";
import { announce } from "@/lib/announce";
import { Waiting } from "@/components/Waiting";
import { withFix } from "@/lib/messages";
import { ACCEPTED_TEXT, pickFile, putFile, sentText, type Picked } from "@/lib/report/attach";
import { focusOn, held } from "@/lib/focus";
import { LATER_MONTH, mayReadMonth } from "@/lib/key-limits";
import { monthName } from "@/lib/report/format";
import { FORMATS, MONTH, UPLOAD_TYPES, exportFormSchema, monthNotInFuture, type ExportForm, type Format } from "@/lib/report/input";
import { TookTooLong, withTimeLimit } from "@/lib/time-limit";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";

const FORMAT_LABELS: Record<Format, string> = { csv: "CSV", xlsx: "Excel (.xlsx)", pdf: "PDF" };

/** Why this month cannot take a file, or "" when it can. */
function monthProblem(month: string, reportsFrom?: string | null): string {
  if (!month) return "Choose the month first.";
  if (!MONTH.test(month)) return "Use a month like 2026-10";
  if (!mayReadMonth(reportsFrom, month)) return LATER_MONTH;
  return monthNotInFuture(month, new Date()) ? "" : "That month has not started.";
}

/**
 * The export form. What the visitor picks (month, format, summary switch, attachment) lives in the
 * Reports context, so the key bar and the result alerts read the same state. React Hook Form stays
 * as the validator: it holds a mirror of those four values, kept in step both ways, and the Zod
 * schema runs over it at submit.
 */
export function ReportForm({ reportsFrom }: { reportsFrom?: string | null } = {}) {
  const { state, busy, setMonth, setFormat, setIncludeSummary, setAttachment, setError, exportReport, stopExport } = useReports();
  const form = useForm<ExportForm>({
    resolver: zodResolver(exportFormSchema),
    defaultValues: { format: state.format, month: state.month, includeSummary: state.includeSummary },
    // checked on leaving a box or on Export: a year typed digit by digit is not refused at its first digit
    reValidateMode: "onBlur",
  });
  const { control, handleSubmit, setValue, getValues, formState } = form;
  const [uploading, setUploading] = useState(false);
  const one = useOnePress(busy || uploading);
  const [sent, setSent] = useState("");
  const [uploadProblem, setUploadProblem] = useState("");
  // The file of a failed upload, so it can be sent again without choosing it again.
  const [unsent, setUnsent] = useState<Extract<Picked, { ok: true }> | undefined>(undefined);
  const [dragging, setDragging] = useState(false);
  const upload = useRef<AbortController | undefined>(undefined);
  // The button stays off until the page is interactive, so an early click cannot submit the form as a plain page load.
  const [ready, setReady] = useState(false);
  useEffect(() => setReady(true), []);
  // Firefox and Safari on a computer have no month picker: the box is plain text there, so its form is written beside it
  const [typed, setTyped] = useState(false);
  useEffect(() => {
    const probe = document.createElement("input");
    probe.setAttribute("type", "month");
    setTyped(probe.type !== "month");
  }, []);
  // another key, or a sign out: a file still on its way belongs to the old account
  const uploadedAs = useRef(state.tenantKey);
  useEffect(() => {
    if (uploadedAs.current === state.tenantKey) return;
    uploadedAs.current = state.tenantKey;
    upload.current?.abort();
    upload.current = undefined;
    setUploading(false);
    setSent("");
    setUnsent(undefined);
    setUploadProblem("");
  }, [state.tenantKey]);
  const attachment = state.attachment;
  const attached = attachment?.filename;
  useEffect(() => {
    if (attached) announce(`Attached ${attached}.`);
  }, [attached]);
  const thisMonth = ready ? new Date().toISOString().slice(0, 7) : undefined;

  // A change made through the context (not through these controls) reaches the validator too.
  useEffect(() => {
    const revalidate = { shouldValidate: formState.isSubmitted };
    if (getValues("format") !== state.format) setValue("format", state.format, revalidate);
    if (getValues("month") !== state.month) setValue("month", state.month, { shouldValidate: formState.isSubmitted && document.activeElement?.id !== "month" });
    if (getValues("includeSummary") !== state.includeSummary) setValue("includeSummary", state.includeSummary, revalidate);
    if (getValues("attachment")?.objectKey !== state.attachment?.objectKey) setValue("attachment", state.attachment, revalidate);
  }, [state.format, state.month, state.includeSummary, state.attachment, getValues, setValue, formState.isSubmitted]);

  async function onSubmit(): Promise<void> {
    // the button stays focusable while busy, so a press then is turned away here, and said
    if (one.turnedAway("export")) return;
    // said on the Month box before anything is asked of the server
    if (state.month && MONTH.test(state.month) && !mayReadMonth(reportsFrom, state.month)) {
      form.setError("month", { type: "manual", message: LATER_MONTH });
      focusOn(document.getElementById("month"));
      return;
    }
    await exportReport();
  }

  /** A month filled in only in part reads as empty, and a form to type it in is not what the box takes. */
  function unfinishedMonthBox(): void {
    const box = document.getElementById("month") as HTMLInputElement | null;
    if (box?.validity.badInput) form.setError("month", { type: "manual", message: "Finish the month, or clear it." });
  }

  async function send(picked: Extract<Picked, { ok: true }>): Promise<void> {
    const { file, type } = picked;
    if (!state.tenantKey) {
      setUploadProblem("Add your key above first.");
      return;
    }
    // a file is kept under its month, so a missing or mistyped one is said on the Month box and not as a bad file
    const wrongMonth = monthProblem(state.month, reportsFrom);
    if (wrongMonth) {
      form.setError("month", { type: "manual", message: wrongMonth });
      focusOn(document.getElementById("month"));
      setSent("");
      setUnsent(picked);
      setUploadProblem(`${file.name} is not attached yet.`);
      return;
    }
    form.clearErrors("month");
    const controller = new AbortController();
    upload.current?.abort();
    upload.current = controller;
    setUploading(true);
    setSent("");
    setUnsent(undefined);
    setUploadProblem("");
    try {
      const request = { apiKey: state.tenantKey, month: state.month, filename: file.name, contentType: type, size: file.size };
      // One time limit for both steps: asking for the upload address, then sending the file to it.
      const outcome = await withTimeLimit(async (signal) => {
        const signed = await createUploadUrlAction(request, controller.signal);
        if (!signed.ok) return { error: signed.code === "not_configured" ? `${signed.message} Reports are made without a source file.` : signed.message, never: signed.code === "not_configured" };
        if (controller.signal.aborted) return { error: "" };
        signal.addEventListener("abort", () => controller.abort(), { once: true });
        const arrived = await putFile(signed.url, file, type, controller.signal, (done, total) => setSent(sentText(done, total)));
        return arrived ? { objectKey: signed.objectKey } : { error: "The upload failed. Try again." };
      });
      if (upload.current !== controller || controller.signal.aborted) return;
      if (!outcome.objectKey) {
        setUploadProblem(withFix(outcome.error ?? "The upload failed. Try again."));
        // nothing to retry on a server that takes no files
        setUnsent(outcome.never ? undefined : picked);
        return;
      }
      setAttachment({ objectKey: outcome.objectKey, filename: file.name });
    } catch (err) {
      // A stop is the person's own doing and has already said so. A time limit also aborts the send, so it is told apart first.
      if (upload.current !== controller) return;
      if (err instanceof TookTooLong) setUploadProblem("The upload took too long. Try again.");
      else if (!controller.signal.aborted) setUploadProblem("The upload failed. Try again.");
      else return;
      setUnsent(picked);
    } finally {
      if (upload.current === controller) setUploading(false);
    }
  }

  async function onFiles(files: File[]): Promise<void> {
    if (!files.length) return;
    setError(undefined);
    setAttachment(undefined);
    setUnsent(undefined);
    const picked = pickFile(files);
    if (!picked.ok) {
      setUploadProblem(picked.message);
      return;
    }
    await send(picked);
  }

  function stopUpload(): void {
    upload.current?.abort();
    upload.current = undefined;
    setUploading(false);
    setUploadProblem("Upload stopped. No file is attached.");
  }

  // A file dropped anywhere on the page, or a screenshot pasted into it, is taken as the source document. Without this a
  // drop that missed the box would leave the page to show the file, and lose what was typed.
  const take = useRef(onFiles);
  take.current = onFiles;
  const free = useRef(true);
  free.current = !busy && !uploading;
  const receive = useCallback((files: FileList | File[] | undefined | null): boolean => {
    if (!files || files.length === 0) return false;
    if (free.current) void take.current([...files]);
    else setUploadProblem("Still busy, so that file was not added. Add it again when this finishes.");
    return true;
  }, []);
  useEffect(() => {
    const carriesFiles = (e: DragEvent) => Boolean(e.dataTransfer?.types.includes("Files"));
    const over = (e: DragEvent) => {
      if (!carriesFiles(e)) return;
      e.preventDefault();
      setDragging(true);
    };
    const leave = (e: DragEvent) => {
      if (e.relatedTarget === null) setDragging(false);
    };
    const drop = (e: DragEvent) => {
      if (!carriesFiles(e)) return;
      e.preventDefault();
      setDragging(false);
      receive(e.dataTransfer?.files);
    };
    const paste = (e: ClipboardEvent) => {
      // copying a spreadsheet cell leaves the words and a picture of them: pasted into a box, the words are what was meant
      const typing = e.target instanceof Element && e.target.closest("input:not([type=file]), textarea") !== null;
      if (typing && e.clipboardData?.types.includes("text/plain")) return;
      if (receive(e.clipboardData?.files)) e.preventDefault();
    };
    window.addEventListener("dragover", over);
    window.addEventListener("dragleave", leave);
    window.addEventListener("drop", drop);
    window.addEventListener("paste", paste);
    return () => {
      window.removeEventListener("dragover", over);
      window.removeEventListener("dragleave", leave);
      window.removeEventListener("drop", drop);
      window.removeEventListener("paste", paste);
    };
  }, [receive]);

  return (
    <Card>
      <CardHeader>
        <CardTitle>Export a report</CardTitle>
        <CardDescription>Pick a format and a month. The file downloads when it is ready.</CardDescription>
      </CardHeader>
      <CardContent>
        <form data-forgets="a month and a format picked again in two presses" onSubmit={(e) => void held(() => handleSubmit(onSubmit, unfinishedMonthBox)(e))} className="flex flex-col gap-5" noValidate aria-busy={busy}>
          <div className="flex flex-col gap-2">
            <Label htmlFor="format">Format</Label>
            <Controller
              control={control}
              name="format"
              render={({ field }) => (
                <Select
                  value={state.format}
                  onValueChange={(v) => {
                    if (setFormat(v)) field.onChange(v);
                  }}
                  disabled={busy}
                >
                  <SelectTrigger id="format" aria-label="Format">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {FORMATS.map((f) => (
                      <SelectItem key={f} value={f}>
                        {FORMAT_LABELS[f]}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              )}
            />
          </div>

          <div className="flex flex-col gap-2">
            <Label htmlFor="month">Month</Label>
            <Controller
              control={control}
              name="month"
              render={({ field }) => (
                <Input
                  id="month"
                  type="month"
                  max={thisMonth}
                  min={reportsFrom ?? undefined}
                  aria-describedby={formState.errors.month ? "month-limit month-error" : "month-limit"}
                  readOnly={busy}
                  aria-disabled={busy || undefined}
                  aria-invalid={Boolean(formState.errors.month)}
                  name={field.name}
                  ref={field.ref}
                  onBlur={field.onBlur}
                  value={state.month}
                  onChange={(e) => {
                    field.onChange(e);
                    setMonth(e.target.value);
                    if (!monthProblem(e.target.value, reportsFrom)) form.clearErrors("month");
                  }}
                />
              )}
            />
            <p className="text-muted-foreground text-sm" id="month-limit">
              {typed ? "Type the year and month, like 2026-10. " : ""}
              {reportsFrom ? `Any month from ${monthName(reportsFrom)} up to this one.` : "Any month up to this one."}
            </p>
            {formState.errors.month ? (
              <p className="text-destructive text-sm" role="alert" id="month-error">
                {formState.errors.month.message}
              </p>
            ) : null}
          </div>

          <div className="flex items-start gap-3">
            <Controller
              control={control}
              name="includeSummary"
              render={({ field }) => (
                <Switch
                  id="includeSummary"
                  checked={state.includeSummary}
                  onCheckedChange={(v) => {
                    if (busy && one.turnedAway("summary")) return;
                    field.onChange(v);
                    setIncludeSummary(v);
                  }}
                  aria-disabled={busy || undefined}
                />
              )}
            />
            <div className="flex flex-col gap-1">
              {/* COPY-OK: the control is named for the AI summary */}
              <Label htmlFor="includeSummary">Include AI summary</Label>
              <p className="text-muted-foreground text-sm">A model writes it, or a fixed summary if no model answers. Every figure is checked against the data.</p>
            </div>
          </div>

          {/* when "Stop", "Remove file" or "Try the upload again" goes away, the focus comes back to the file box */}
          <div className={dragging ? "dropzone over flex flex-col gap-2" : "dropzone flex flex-col gap-2"} data-focus-home>
            <Label htmlFor="source">Source document</Label>
            <p className="text-muted-foreground text-sm" id="source-limits">
              Optional. One {ACCEPTED_TEXT} file, up to 10 MB.
            </p>
            <p className="text-muted-foreground text-sm">The export names this file; what is inside it is not read or copied in.</p>
            <Input
              id="source"
              type="file"
              accept={[...UPLOAD_TYPES, ".pdf", ".csv", ".png", ".jpg", ".jpeg", ".jfif", ".xlsx"].join(",")}
              aria-describedby="source-limits"
              data-focus-target
              aria-disabled={busy || uploading || undefined}
              onClick={(e) => {
                // the file chooser is not opened while a file is on its way or a report is being made, and that is said
                if (free.current) return;
                e.preventDefault();
                setUploadProblem("Still busy, so a file cannot be chosen yet. Choose it when this finishes.");
              }}
              onChange={(e) => {
                const files = [...(e.target.files ?? [])];
                // cleared, so choosing the same file again after a failure is a change the page hears
                e.target.value = "";
                receive(files);
              }}
            />
            <p className="text-muted-foreground text-sm">Drop a file here, paste a screenshot, or choose one.</p>
            {uploading ? (
              <>
                <Waiting what="Uploading" onStop={stopUpload} />
                {sent ? <p className="answered text-muted-foreground text-sm">{sent}</p> : null}
              </>
            ) : null}
            {uploadProblem ? (
              <p className="text-destructive text-sm" role="alert">
                {uploadProblem}{" "}
                {unsent ? (
                  <button type="button" className="linkish" onClick={() => void send(unsent)}>
                    Try the upload again
                  </button>
                ) : null}
              </p>
            ) : null}
            {attachment && !uploading ? (
              <p className="text-sm">
                Attached {attachment.filename}.{" "}
                <button type="button" className="linkish" onClick={() => setAttachment(undefined)} disabled={busy}>
                  Remove file
                </button>
              </p>
            ) : null}
          </div>

          <ExportResult />

          {/* when "Stop" goes away, the focus comes back to the button that started the export */}
          <div data-focus-home>
            {/* aria-disabled while it works, so a person on the keyboard keeps their place */}
            <Button type="submit" data-focus-target data-again-safe disabled={!ready} aria-disabled={busy || uploading || undefined}>
              {busy ? "Exporting" : "Export report"}
            </Button>
            {busy ? <Waiting what="Making the file" onStop={stopExport} /> : null}
          </div>
        </form>
        {one.note}
      </CardContent>
    </Card>
  );
}
