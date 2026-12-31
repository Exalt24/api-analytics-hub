import type { ReportData } from "@/lib/report/data";
import { plainAmount } from "@/lib/report/format";
import { wide } from "@/lib/report/wide";
import type { ReportSummary } from "@/lib/report/summary-types";

const Q = String.fromCharCode(34);

// Quote a cell holding a comma, a double quote or a line break. Text starting with = + - or @
// gets a leading apostrophe so a spreadsheet does not run it as a formula. `numeric` cells are
// numbers formatted here, where a leading minus is a sign.
export function csvCell(value: string, numeric = false): string {
  let cell = value;
  if (!numeric && /^[=+\-@\t\r]/.test(cell)) cell = "'" + cell;
  if (!/[,\r\n\x22]/.test(cell)) return cell;
  return Q + cell.replace(/\x22/g, Q + Q) + Q;
}

function row(cells: string[], numericAt: number[] = []): string {
  return cells.map((c, i) => csvCell(c, numericAt.includes(i))).join(",");
}

// One row for each day and one column for each figure, then the month's totals on a row dated `total`. A column is named for its metric,
// with the currency added to a money column when the file holds two, since the `currency` column can then name neither. The rows dated note (a month not over), summary, summary_source and source_document carry the prose.
export function buildCsv(data: ReportData, summary?: ReportSummary): string {
  const { columns, rows, totals } = wide(data.daily, data.totals);
  const currencies = [...new Set(columns.flatMap((c) => (c.unit === "minor_currency" && c.currency ? [c.currency] : [])))];
  const shared = currencies.length === 1 ? currencies[0] : "";
  const name = (column: (typeof columns)[number]): string =>
    column.currency && (currencies.length > 1 ? column.unit === "minor_currency" : columns.filter((c) => c.metricKey === column.metricKey).length > 1)
      ? `${column.metricKey}_${column.currency}`
      : column.metricKey;
  const header = ["date", ...columns.map(name), "currency"];
  const figures = (date: string, cells: (bigint | undefined)[]): string =>
    row([date, ...cells.map((v, i) => (v === undefined ? "" : plainAmount(v, columns[i].unit, columns[i].currency))), shared], columns.map((_, i) => i + 1));
  const words = (...cells: string[]): string => row([...cells, ...Array<string>(Math.max(header.length - cells.length, 0)).fill("")]);

  const lines: string[] = [row(header), ...rows.map((r) => figures(r.date, r.cells)), figures("total", totals)];
  if (data.unfinished) lines.push(words("note", data.unfinished.note));
  if (data.partial) lines.push(words("note", data.partial));
  if (data.late) lines.push(words("note", data.late));
  if (summary) {
    lines.push(words("summary", summary.headline));
    for (const h of summary.highlights) lines.push(words("summary", h));
    lines.push(words("summary_source", summary.source, ""));
  }
  if (data.attachment) {
    // the name only: the storage path holds the tenant id and means nothing to a reader
    lines.push(words("source_document", data.attachment.filename));
  }
  return lines.join("\r\n") + "\r\n";
}
