import ExcelJS from "exceljs";
import type { ReportData } from "@/lib/report/data";
import { currencyExponent, monthName, plainAmount, type Unit } from "@/lib/report/format";
import type { ReportSummary } from "@/lib/report/summary-types";
import { averageOrder, wide } from "@/lib/report/wide";

/** A number cell and its display format. Money goes in as its exact decimal text parsed once, so 12,345.67 stays 12345.67. */
function cellValue(value: bigint, unit: Unit, currency: string | null): { value: number; numFmt: string } {
  const plain = plainAmount(value, unit, currency);
  if (unit === "count") return { value: Number(plain), numFmt: "#,##0" };
  if (unit === "milli_count") return { value: Number(plain), numFmt: plain.includes(".") ? "#,##0.###" : "#,##0" };
  const exponent = currencyExponent(currency ?? "USD");
  return { value: Number(plain), numFmt: exponent === 0 ? "#,##0" : "#,##0.00" };
}

export async function buildXlsx(data: ReportData, summary?: ReportSummary): Promise<Buffer> {
  const wb = new ExcelJS.Workbook();
  wb.creator = "api-analytics-hub";

  const info = wb.addWorksheet("Summary");
  info.columns = [
    { header: "Field", key: "field", width: 22 },
    { header: "Value", key: "value", width: 100 },
  ];
  info.addRow({ field: "Tenant", value: data.tenantName });
  info.addRow({ field: "Month", value: data.month });
  info.addRow({ field: "Month name", value: monthName(data.month) });
  if (data.unfinished) info.addRow({ field: "Month to date", value: data.unfinished.note });
  if (data.partial) info.addRow({ field: "Part month", value: data.partial });
  if (data.late) info.addRow({ field: "Part figures", value: data.late });
  if (summary) {
    info.addRow({ field: "Summary source", value: summary.source });
    info.addRow({ field: "Headline", value: summary.headline });
    summary.highlights.forEach((h, i) => info.addRow({ field: `Highlight ${i + 1}`, value: h }));
  }
  if (data.attachment) {
    info.addRow({ field: "Source document", value: data.attachment.filename });
  }
  info.getRow(1).font = { bold: true };

  const totals = wb.addWorksheet("Totals");
  totals.columns = [
    { header: "Metric key", key: "metricKey", width: 24 },
    { header: "Metric", key: "label", width: 28 },
    { header: "Total", key: "total", width: 18 },
    { header: "Currency", key: "currency", width: 10 },
    { header: "Days with data", key: "days", width: 16 },
  ];
  totals.getRow(1).font = { bold: true };
  for (const t of data.totals) {
    const row = totals.addRow({ metricKey: t.metricKey, label: t.label, total: 0, currency: t.currency ?? "", days: t.daysWithData });
    const c = cellValue(t.total, t.unit, t.currency);
    row.getCell("total").value = c.value;
    row.getCell("total").numFmt = c.numFmt;
  }
  const average = averageOrder(data.totals.map((t) => ({ metricKey: t.metricKey, currency: t.currency, amount: t.total })));
  if (average) {
    const row = totals.addRow({ metricKey: "average_order_value", label: "Avg order value", total: 0, currency: average.currency ?? "" });
    const c = cellValue(average.value, "minor_currency", average.currency);
    row.getCell("total").value = c.value;
    row.getCell("total").numFmt = c.numFmt;
  }

  // one row for each day and one column for each figure, as the CSV and the PDF lay the month out
  const table = wide(data.daily, data.totals);
  const several = new Set(data.totals.flatMap((t) => (t.currency ? [t.currency] : []))).size > 1;
  const only = data.totals.find((t) => t.currency)?.currency;
  const daily = wb.addWorksheet("Daily", { views: [{ state: "frozen", xSplit: 1, ySplit: 1 }] });
  daily.columns = [
    { header: "Date", key: "date", width: 14 },
    ...table.columns.map((c) => ({ header: c.unit === "minor_currency" && c.currency ? `${c.label} (${several ? c.currency : only})` : c.label, key: c.id, width: 22 })),
  ];
  daily.getRow(1).font = { bold: true };
  for (const r of [...table.rows, { date: "Total", cells: table.totals }]) {
    const row = daily.addRow({ date: r.date });
    r.cells.forEach((value, i) => {
      if (value === undefined) return;
      const c = cellValue(value, table.columns[i].unit, table.columns[i].currency);
      row.getCell(i + 2).value = c.value;
      row.getCell(i + 2).numFmt = c.numFmt;
    });
    if (r.date === "Total") row.font = { bold: true };
  }

  const out = await wb.xlsx.writeBuffer();
  return Buffer.from(out);
}
