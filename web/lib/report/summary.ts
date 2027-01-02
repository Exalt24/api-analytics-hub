/**
 * The written summary on an export.
 *
 * A model drafts it through the Vercel AI SDK (`generateText` with `Output.object`,
 * so the reply is a Zod-validated object, not free text). The figure guard
 * (guard.ts) then reads every sentence. A summary that cites a number the data does
 * not hold is sent back once with the offending figures named. If the second try is
 * also refused, or the model is unreachable, or no key is set, the export carries a
 * plain template built from the totals, and says in every format that it did.
 *
 * The template is built from the same data and passes the same guard; a test holds that
 * over generated data.
 */
import { generateText, Output, type LanguageModel } from "ai";
import { createAnthropic } from "@ai-sdk/anthropic";
import { createOpenAICompatible } from "@ai-sdk/openai-compatible";
import { z } from "zod";
import type { ReportData } from "@/lib/report/data";
import { checkFigures } from "@/lib/report/guard";
import { displayAmount, monthName, namedDollar, plainAmount } from "@/lib/report/format";
import type { ReportSummary } from "@/lib/report/summary-types";
import { TookTooLong, withTimeLimit } from "@/lib/time-limit";

export const MAX_ATTEMPTS = 2;

/** One budget for every model call of one export. Past it the export carries the template, so a slow or silent model costs the reader seconds and not minutes. */
export const SUMMARY_DEADLINE_MS = 25_000;

export const DEFAULT_MODEL = "claude-haiku-4-5";

/** The model for this process, or null when no key is configured (then the template is used). */
export function modelFromEnv(env: Record<string, string | undefined> = process.env): LanguageModel | null {
  const apiKey = env.ANTHROPIC_API_KEY;
  if (!apiKey) return openAICompatibleFromEnv(env);
  const provider = createAnthropic({ apiKey, ...(env.ANTHROPIC_BASE_URL ? { baseURL: env.ANTHROPIC_BASE_URL } : {}) });
  return provider(env.ANTHROPIC_MODEL ?? DEFAULT_MODEL);
}

/**
 * A second way in for any provider that speaks the OpenAI chat format (Gemini, Groq, OpenRouter, a local server):
 * OPENAI_COMPATIBLE_API_KEY, OPENAI_COMPATIBLE_BASE_URL and OPENAI_COMPATIBLE_MODEL, all three required, used only when no
 * Anthropic key is set. The same guard, retry and template fallback apply to whatever it returns.
 */
function openAICompatibleFromEnv(env: Record<string, string | undefined>): LanguageModel | null {
  const apiKey = env.OPENAI_COMPATIBLE_API_KEY;
  const baseURL = env.OPENAI_COMPATIBLE_BASE_URL;
  const model = env.OPENAI_COMPATIBLE_MODEL;
  if (!apiKey || !baseURL || !model) return null;
  return createOpenAICompatible({ name: "openai-compatible", apiKey, baseURL, supportsStructuredOutputs: true })(model);
}

function plural(n: number, word: string): string {
  return `${n} ${word}${n === 1 ? "" : "s"}`;
}

/** The fallback: one sentence per total, with nothing but the data's own figures. */
export function templateSummary(data: ReportData, fallbackReason?: string): ReportSummary {
  const highlights = data.totals.map(
    (t) => `${namedDollar(t.label, t, data.totals)} totalled ${displayAmount(t.total, t.unit, t.currency)} over ${plural(t.daysWithData, "day")} with data.`,
  );
  return {
    source: "template",
    headline: `Stored figures for ${monthName(data.month)}`,
    highlights,
    ...(fallbackReason ? { fallbackReason } : {}),
  };
}

/** The structure the model must return. `metricKey` can only be a metric that is in the data. */
export function summarySchema(data: ReportData) {
  const keys = [...new Set(data.totals.map((t) => t.metricKey))];
  const [first, ...rest] = keys;
  if (first === undefined) throw new Error("no metrics to summarise");
  return z.object({
    headline: z.string().min(1).max(200),
    highlights: z
      .array(z.object({ metricKey: z.enum([first, ...rest]), text: z.string().min(1).max(300) }))
      .min(1)
      .max(6),
  });
}

/**
 * The highlights a reader could not understand on their own. Each must be a whole sentence that names its metric:
 * a bare figure, a "Label: figure" line or a sentence that never says what it is counting is returned here.
 */
export function unclearHighlights(highlights: ReadonlyArray<{ metricKey: string; text: string }>, data: ReportData): string[] {
  const labels = new Map(data.totals.map((t) => [t.metricKey, t.label]));
  return highlights
    .filter(({ metricKey, text }) => {
      const sentence = text.trim();
      const stem = (labels.get(metricKey) ?? "").replace(/s$/i, "").replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      const name = new RegExp(`\\b${stem}s?\\b`, "i");
      if (!stem || !name.test(sentence) || !/^[A-Z0-9]/.test(sentence) || !/[.!?]$/.test(sentence)) return true;
      if (/:\s*[^\w\s]?\d/.test(sentence)) return true;
      // something has to be said about the metric: a word that is not its name, a currency code or "total"
      const rest = sentence.replace(name, " ").replace(/\b([A-Z]{3}|[Tt]otal)\b/g, " ");
      return !/[a-z]{2,}/.test(rest);
    })
    .map((h) => h.text);
}

/**
 * The model copies figures as it was given them, bare: "1404.00". In the reader's report they are written as the rest of the report writes them,
 * "$1,404.00". Run after the guard, which checked the figures themselves.
 */
export function written(sentence: string, data: ReportData): string {
  const figures = new Map<string, { shown: string; currency: string | null }>();
  const year = data.month.slice(0, 4);
  for (const [value, unit, currency] of [
    ...data.totals.map((t) => [t.total, t.unit, t.currency] as const),
    ...data.daily.map((r) => [r.value, r.unit, r.currency] as const),
  ]) {
    const plain = plainAmount(value, unit, currency);
    const shown = displayAmount(value, unit, currency);
    // a count that reads as the report's own year is left alone, so that "October 2026" stays one
    if (plain !== shown && plain !== year) figures.set(plain, { shown, currency: unit === "minor_currency" ? currency : null });
  }
  if (figures.size === 0) return sentence;
  const longest = [...figures.keys()].sort((a, b) => b.length - a.length).map((f) => f.replace(/\./g, "\\."));
  const found = new RegExp(`(?<![\\d.,])(?:([A-Z]{3}) |\\$ ?)?(${longest.join("|")})(?: ([A-Z]{3})\\b)?(?!\\d|[.,]\\d)`, "g");
  return sentence.replace(found, (whole, before: string | undefined, plain: string, after: string | undefined) => {
    const figure = figures.get(plain) as { shown: string; currency: string | null };
    const codes = [before, after].filter(Boolean);
    // a currency the figure does not have is the model's own words, so the sentence is left as it was checked
    if (codes.some((code) => code !== figure.currency)) return whole;
    return figure.shown;
  });
}

/** The data as the model sees it: the same plain figures the guard will accept. */
export function dataForPrompt(data: ReportData): string {
  const lines: string[] = [`Report month: ${monthName(data.month)} (${data.month})`, "", "Month totals:"];
  for (const t of data.totals) {
    const cur = t.currency ? ` ${t.currency}` : "";
    lines.push(`- metricKey ${t.metricKey} | ${t.label} | total ${plainAmount(t.total, t.unit, t.currency)}${cur} | days with data ${t.daysWithData}`);
  }
  lines.push("", "Daily values (date | metricKey | value):");
  for (const r of data.daily) lines.push(`${r.date} | ${r.metricKey} | ${plainAmount(r.value, r.unit, r.currency)}`);
  return lines.join("\n");
}

// COPY-OK: model instructions, not screen text
const SYSTEM = [
  "You write the short summary at the top of a monthly analytics report.",
  "Use only figures that appear in the data below. Copy each one as written, in digits.",
  "Do not round, add, subtract, average, or give a percentage. Do not write a number as a word.",
  "Do not name a cause the data does not show. Write plain, specific sentences.",
  // COPY-OK: model instructions, not screen text
  "Write each highlight as one full sentence that starts with a capital letter, ends with a period and names its metric with the words used in the month totals. Never write a bare figure or a label followed by a colon.",
].join(" ");

export type SummaryOutcome = {
  summary: ReportSummary;
  /** How many model calls were made. */
  attempts: number;
  /** The figures the guard refused, one list per refused attempt. */
  refused: string[][];
  /** The last failure in full, for a log. The report shows only the short reason. */
  detail: string;
};

function describe(err: unknown): string {
  return err instanceof Error ? err.message.slice(0, 160) : "unknown error";
}

export async function generateSummary(
  data: ReportData,
  model: LanguageModel | null,
  maxAttempts: number = MAX_ATTEMPTS,
  deadlineMs: number = SUMMARY_DEADLINE_MS,
): Promise<SummaryOutcome> {
  if (!model) {
    return { summary: templateSummary(data, "no model key is configured"), attempts: 0, refused: [], detail: "no model key is configured" };
  }
  const schema = summarySchema(data);
  const refused: string[][] = [];
  let feedback = "";
  let lastFailure = "";
  let reason = "";
  let attempts = 0;
  const endsAt = Date.now() + deadlineMs;
  for (let n = 0; n < maxAttempts && Date.now() < endsAt; n += 1) {
    attempts += 1;
    try {
      const result = await withTimeLimit(
        (abortSignal) =>
          generateText({
            model,
            system: SYSTEM,
            prompt: `${dataForPrompt(data)}${feedback}`,
            output: Output.object({ schema }),
            maxRetries: 0,
            abortSignal,
            // a few short sentences need no reasoning pass, and a reasoning model spends tens of seconds on one
            providerOptions: { anthropic: { thinking: { type: "disabled" } } },
          }),
        endsAt - Date.now(),
      );
      const out = result.output;
      const verdict = checkFigures([out.headline, ...out.highlights.map((h) => h.text)], data);
      if (!verdict.ok) {
        refused.push(verdict.violations);
        lastFailure = `the summary cited figures not in the data (${verdict.violations.join(", ")})`;
        reason = "the model's summary cited figures that are not in the data";
        // COPY-OK: model instructions, not screen text
        feedback = `\n\nRefused. These figures are not in the data: ${verdict.violations.join(", ")}. Write it again with figures from the data only.`;
        continue;
      }
      const unclear = unclearHighlights(out.highlights, data);
      if (unclear.length === 0) {
        return {
          summary: { source: "ai", headline: written(out.headline, data), highlights: out.highlights.map((h) => written(h.text, data)) },
          attempts,
          refused,
          detail: "",
        };
      }
      lastFailure = `these highlights are not sentences naming their metric: ${unclear.join(" | ").slice(0, 160)}`;
      reason = "the model's summary did not say which metric each figure is";
      // COPY-OK: model instructions, not screen text
      feedback = `\n\nRefused. Each highlight must be one full sentence that names its metric. These are not: ${unclear.join(" | ")}. Write it again.`;
    } catch (err) {
      if (err instanceof TookTooLong) {
        reason = `the model did not answer within ${Math.round(deadlineMs / 1000)} seconds`;
        lastFailure = reason;
        break;
      }
      lastFailure = `the model call failed (${describe(err)})`;
      reason = "the model call failed";
      // COPY-OK: model instructions, not screen text
      feedback = `\n\nThe last reply was not a valid summary object (${describe(err)}). Return the object in the format given.`;
    }
  }
  return {
    summary: templateSummary(data, `${reason}; tried ${plural(attempts, "time")}`),
    attempts,
    refused,
    detail: lastFailure,
  };
}
