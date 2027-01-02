import { PDFDocument, StandardFonts, rgb, type PDFFont, type PDFPage } from "pdf-lib";
import type { ReportData } from "@/lib/report/data";
import { displayAmount, monthName, namedDollar, type Unit } from "@/lib/report/format";
import { AOV_KEY, averageOrder, columnChange, comparedFigure, percentChange, wide } from "@/lib/report/wide";
import type { ReportSummary } from "@/lib/report/summary-types";

const PAGE = { width: 595, height: 842 };
const MARGIN = 48;
const BODY = 10;
const LEADING = 14;
const INK = rgb(0.08, 0.09, 0.1);
const BAR = rgb(0.1, 0.39, 0.84);
const RULE = rgb(0.6, 0.62, 0.66);
/** The day table: the date, then at most this many figures side by side. More figures than that go in a second table. */
const DATE_WIDTH = 68;
const PER_TABLE = 5;
const TABLE_TEXT = 9;
// the day rows sit closer than the prose, so a month of 31 days and its total stay on one page
const TABLE_LEADING = 12;
// where a total's amount ends, measured from the left margin
const AMOUNT_RIGHT = 240;
const CHART_HEIGHT = 80;
/** The Total row never stands alone on a page: it takes the last few days with it. */
const KEEP_WITH_TOTAL = 4;

/** The standard PDF fonts encode WinAnsi: Latin-1 plus curly quotes, dashes, the euro sign and a few more. A tenant name with anything else would throw, so it becomes `?`. */
const NOT_WIN_ANSI = /[^\x20-\x7E\xA0-\xFF\u20AC\u201A\u0192\u201E\u2026\u2020\u2021\u02C6\u2030\u0160\u2039\u0152\u017D\u2018\u2019\u201C\u201D\u2022\u2013\u2014\u02DC\u2122\u0161\u203A\u0153\u017E\u0178]/g;

export function pdfSafe(text: string): string {
  return text.replace(NOT_WIN_ANSI, "?");
}

/** A single word wider than a line (a long file name with no spaces) is cut into pieces that fit, since word wrapping alone would leave it running off the page. */
function splitLongWords(words: string[], font: PDFFont, size: number, maxWidth: number): string[] {
  const out: string[] = [];
  for (const word of words) {
    let rest = word;
    while (font.widthOfTextAtSize(rest, size) > maxWidth && rest.length > 1) {
      let cut = rest.length - 1;
      while (cut > 1 && font.widthOfTextAtSize(rest.slice(0, cut), size) > maxWidth) cut -= 1;
      out.push(rest.slice(0, cut));
      rest = rest.slice(cut);
    }
    out.push(rest);
  }
  return out;
}

function wrap(text: string, font: PDFFont, size: number, maxWidth: number): string[] {
  const out: string[] = [];
  let current = "";
  for (const word of splitLongWords(text.split(/\s+/).filter(Boolean), font, size, maxWidth)) {
    const next = current ? `${current} ${word}` : word;
    if (font.widthOfTextAtSize(next, size) > maxWidth && current) {
      out.push(current);
      current = word;
    } else {
      current = next;
    }
  }
  if (current) out.push(current);
  return out;
}

/** How a figure moved, written after it: ", up 12%". Nothing when either side is missing or there was nothing before. */
export function changeText(current: bigint | undefined, previous: bigint | undefined): string {
  const change = percentChange(current, previous);
  return change ? `, ${change}` : "";
}

export async function buildPdf(data: ReportData, summary?: ReportSummary): Promise<Buffer> {
  const doc = await PDFDocument.create();
  doc.setTitle(pdfSafe(`${data.tenantName} report ${data.month}`));
  doc.setProducer("api-analytics-hub");
  const text = await doc.embedFont(StandardFonts.Helvetica);
  const bold = await doc.embedFont(StandardFonts.HelveticaBold);

  let page: PDFPage = doc.addPage([PAGE.width, PAGE.height]);
  let y = PAGE.height - MARGIN;

  const ensure = (needed: number): void => {
    if (y - needed < MARGIN) {
      page = doc.addPage([PAGE.width, PAGE.height]);
      y = PAGE.height - MARGIN;
    }
  };
  const draw = (s: string, font: PDFFont, size = BODY): void => {
    ensure(LEADING);
    page.drawText(pdfSafe(s), { x: MARGIN, y, size, font, color: INK });
    y -= LEADING;
  };
  const paragraph = (s: string, font: PDFFont = text): void => {
    for (const l of wrap(pdfSafe(s), font, BODY, PAGE.width - 2 * MARGIN)) draw(l, font);
  };
  const heading = (s: string): void => {
    y -= 8;
    ensure(LEADING + 8);
    draw(s, bold, 12);
  };

  ensure(30);
  for (const l of wrap(pdfSafe(`${data.tenantName}`), bold, 18, PAGE.width - 2 * MARGIN)) {
    ensure(24);
    page.drawText(l, { x: MARGIN, y, size: 18, font: bold });
    y -= 24;
  }
  draw(`Monthly report for ${monthName(data.month)} (${data.month})`, text, 11);
  if (data.unfinished) paragraph(`Month to date: ${data.unfinished.note}.`, bold);
  if (data.partial) paragraph(`Part month: ${data.partial}.`, bold);
  if (data.late) paragraph(data.late);

  if (summary) {
    heading("Summary");
    if (summary.source === "ai") draw("Source: AI-written, every figure checked against the data", text, 9);
    paragraph(summary.headline, bold);
    for (const h of summary.highlights) paragraph(`- ${h}`);
  }

  heading("Totals");
  const against = data.comparison;
  const mean = averageOrder(data.totals.map((t) => ({ metricKey: t.metricKey, currency: t.currency, amount: t.total })));
  // what changes are against is said only where some line shows one: earlier days that sold nothing give none
  const changed = [...data.totals, ...(mean ? [{ metricKey: AOV_KEY, currency: mean.currency }] : [])].some((t) => columnChange(t, against) !== undefined);
  if (changed && against) draw(`Change is against ${against.against}.`, text, 9);
  if (changed && against?.days) draw(`It is the change for ${against.days}. That figure is in brackets where the total differs.`, text, 9);
  if (against?.unread) paragraph(against.unread);
  const moved = (metricKey: string, currency: string | null, total: bigint, unit: Unit): string => {
    const change = columnChange({ metricKey, currency }, against);
    if (!change) return "";
    const figure = comparedFigure({ metricKey, currency }, against, total);
    return figure === undefined ? `, ${change}` : `, ${change} (${displayAmount(figure, unit, currency)})`;
  };
  const figureLine = (label: string, value: string, rest: string): void => {
    ensure(LEADING);
    const put = (s: string, x: number): void => page.drawText(s, { x, y, size: BODY, font: text, color: INK });
    put(pdfSafe(label), MARGIN);
    put(pdfSafe(value), MARGIN + AMOUNT_RIGHT - text.widthOfTextAtSize(pdfSafe(value), BODY));
    if (rest) put(pdfSafe(rest), MARGIN + AMOUNT_RIGHT + 16);
    y -= LEADING;
  };
  for (const t of data.totals) {
    const value = displayAmount(t.total, t.unit, t.currency);
    figureLine(namedDollar(t.label, t, data.totals), value, `${t.daysWithData} ${t.daysWithData === 1 ? "day" : "days"}${moved(t.metricKey, t.currency, t.total, t.unit)}`);
  }
  if (mean) {
    const value = displayAmount(mean.value, "minor_currency", mean.currency);
    figureLine("Avg order value", value, moved(AOV_KEY, mean.currency, mean.value, "minor_currency").replace(/^, /, ""));
  }

  const table = wide(data.daily, data.totals);

  // one bar for each day of gross sales, or of the first figure when there are none
  const charted = Math.max(
    table.columns.findIndex((c) => c.metricKey === "gross_sales"),
    0,
  );
  const series = table.rows.map((r) => Number(r.cells[charted] ?? 0n));
  const top = Math.max(0, ...series);
  if (top > 0) {
    const column = table.columns[charted];
    ensure(CHART_HEIGHT + 60);
    heading(`${namedDollar(column.label, column, table.columns)} by day`);
    draw(`Tallest bar: ${displayAmount(BigInt(top), column.unit, column.currency)}`, text, 9);
    const slot = (PAGE.width - 2 * MARGIN) / series.length;
    const base = y - CHART_HEIGHT;
    series.forEach((v, i) => {
      if (v <= 0) return;
      const bar = { x: MARGIN + i * slot + 1, y: base, width: Math.max(slot - 2, 1), height: (v / top) * CHART_HEIGHT };
      // the day still being filled is an outline, so that it is not read as a fall
      if (table.rows[i].date === data.unfinished?.partialDay) page.drawRectangle({ ...bar, borderColor: BAR, borderWidth: 0.8, borderDashArray: [2, 2] });
      else page.drawRectangle({ ...bar, color: BAR });
    });
    page.drawLine({ start: { x: MARGIN, y: base }, end: { x: PAGE.width - MARGIN, y: base }, thickness: 0.5, color: RULE });
    y = base - 12;
    const last = table.rows[table.rows.length - 1].date;
    page.drawText(table.rows[0].date, { x: MARGIN, y, size: 8, font: text, color: INK });
    page.drawText(last, { x: PAGE.width - MARGIN - text.widthOfTextAtSize(last, 8), y, size: 8, font: text, color: INK });
    y -= LEADING;
  }

  heading("Day by day");
  const width = (PAGE.width - 2 * MARGIN - DATE_WIDTH) / PER_TABLE;
  const several = new Set(data.totals.flatMap((t) => (t.currency ? [t.currency] : []))).size > 1;
  for (let from = 0; from < table.columns.length; from += PER_TABLE) {
    const columns = table.columns.slice(from, from + PER_TABLE);
    const line = (first: string, cells: string[], font: PDFFont): void => {
      page.drawText(pdfSafe(first), { x: MARGIN, y, size: TABLE_TEXT, font, color: INK });
      cells.forEach((cell, i) => {
        const value = pdfSafe(cell);
        const right = MARGIN + DATE_WIDTH + (i + 1) * width;
        page.drawText(value, { x: right - font.widthOfTextAtSize(value, TABLE_TEXT), y, size: TABLE_TEXT, font, color: INK });
      });
      y -= TABLE_LEADING;
    };
    const head = (): void =>
      line(
        "Date",
        columns.map((c) => (several && c.currency ? `${c.label} ${c.currency}` : c.label)),
        bold,
      );
    ensure(3 * TABLE_LEADING);
    head();
    const lines = [...table.rows, { date: "Total", cells: table.totals }];
    for (const [index, r] of lines.entries()) {
      const left = lines.length - index;
      const room = (left <= KEEP_WITH_TOTAL ? left : 1) * TABLE_LEADING;
      if (y - room < MARGIN) {
        ensure(room);
        head();
      }
      line(
        r.date,
        columns.map((c, i) => {
          const value = r.cells[from + i];
          return value === undefined ? "-" : displayAmount(value, c.unit, c.currency);
        }),
        r.date === "Total" ? bold : text,
      );
    }
    y -= LEADING;
  }

  if (data.attachment) {
    heading("Source document");
    paragraph(data.attachment.filename);
  }

  const bytes = await doc.save();
  return Buffer.from(bytes);
}
