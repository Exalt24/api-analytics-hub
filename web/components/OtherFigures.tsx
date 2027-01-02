"use client";

import { announce } from "@/lib/announce";
import { KpiCard } from "@/components/KpiCard";
import { WideTable } from "@/components/WideTable";
import { formatCount, formatMoney, type KpiPoint, type MetricInfo } from "@/lib/api";
import { dayNote, METRICS } from "@/lib/kpis";
import { plainAmount } from "@/lib/report/format";
import { saveText } from "@/lib/report/download";

const CORE = new Set<string>(METRICS.map((m) => m.key).concat("customers"));

/** The figures the cards above have no place for: whatever a connected platform stores, named and measured as the server says. */
export function otherPoints(points: readonly KpiPoint[], catalog: Record<string, MetricInfo> | undefined): KpiPoint[] {
  return points.filter((p) => !CORE.has(p.metric_key) && catalog?.[p.metric_key]);
}

export function hasCore(points: readonly KpiPoint[]): boolean {
  return points.some((p) => CORE.has(p.metric_key));
}

export function shownValue(value: number, unit: MetricInfo["unit"], currency: string | null): string {
  if (unit === "minor_currency") return formatMoney(value, currency);
  if (unit === "seconds") return `${(value / 3600).toFixed(1)} h`;
  // ratios and milli counts are stored in thousandths
  if (unit === "ratio" || unit === "milli_count") return (value / 1000).toLocaleString("en-US", { maximumFractionDigits: 1 });
  return formatCount(value);
}

type Column = { key: string; label: string; info: MetricInfo; currency: string | null; byDay: Map<string, number[]> };

export function columnsOf(points: readonly KpiPoint[], catalog: Record<string, MetricInfo>): Column[] {
  const found = new Map<string, Column>();
  const currencies = new Map<string, Set<string>>();
  for (const p of points) {
    const id = `${p.metric_key} ${p.currency ?? ""}`;
    let column = found.get(id);
    if (!column) {
      column = { key: id, label: catalog[p.metric_key].label, info: catalog[p.metric_key], currency: p.currency, byDay: new Map() };
      found.set(id, column);
    }
    column.byDay.set(p.observed_on, [...(column.byDay.get(p.observed_on) ?? []), p.value_numeric]);
    if (p.currency) currencies.set(p.metric_key, (currencies.get(p.metric_key) ?? new Set()).add(p.currency));
  }
  return [...found.values()]
    .map((c) => ({ ...c, label: (currencies.get(c.key.split(" ")[0])?.size ?? 0) > 1 ? `${c.label} (${c.currency})` : c.label }))
    .sort((a, b) => a.label.localeCompare(b.label));
}

/** A count over days is added up. A figure that describes a moment (a balance, a position) is the newest day's, and two accounts' positions are never added. */
export function headline(column: Column): { value: number | null; day: string | null } {
  if (column.info.kind === "delta") return { value: [...column.byDay.values()].flat().reduce((a, v) => a + v, 0), day: null };
  const day = [...column.byDay.keys()].sort().at(-1) ?? null;
  const values = day ? (column.byDay.get(day) ?? []) : [];
  if (values.length > 1 && column.info.unit === "ratio") return { value: null, day };
  return { value: values.reduce((a, v) => a + v, 0), day };
}

const cell = (column: Column, day: string): number | null => {
  const values = column.byDay.get(day);
  if (!values || (values.length > 1 && column.info.unit === "ratio")) return null;
  return values.reduce((a, v) => a + v, 0);
};

const quoted = (text: string) => `"${text.replace(/"/g, '""')}"`;

/** A figure as a spreadsheet adds it up: no currency sign, no thousands separator, no unit word. */
function plainValue(value: number, unit: MetricInfo["unit"], currency: string | null): string {
  if (unit === "minor_currency") return plainAmount(BigInt(Math.round(value)), unit, currency);
  if (unit === "seconds") return (value / 3600).toFixed(2);
  if (unit === "ratio" || unit === "milli_count") return String(value / 1000);
  return String(value);
}

export function otherCsv(columns: readonly Column[], days: readonly string[], today?: string, readTo: string | null = null): string {
  const name = (c: Column) => `${c.label}${c.currency && !c.label.endsWith(`(${c.currency})`) ? ` ${c.currency}` : ""}${c.info.unit === "seconds" ? " (hours)" : ""}`;
  // a note column only when some day is not over or not read in full
  const noted = days.some((day) => dayNote(day, today, readTo));
  const head = ["day", ...columns.map((c) => quoted(name(c))), ...(noted ? ["note"] : [])].join(",");
  const rows = days.map((day) => [day, ...columns.map((c) => {
    const value = cell(c, day);
    return value === null ? "" : plainValue(value, c.info.unit, c.currency);
  }), ...(noted ? [dayNote(day, today, readTo)] : [])].join(","));
  return "\uFEFF" + [head, ...rows].join("\n") + "\n";
}

export function OtherFigures({ points, catalog, fileName, download = true, today, readTo = null }: { points: readonly KpiPoint[]; catalog: Record<string, MetricInfo>; fileName: string; download?: boolean; today?: string; readTo?: string | null }) {
  const columns = columnsOf(points, catalog);
  const days = [...new Set(points.map((p) => p.observed_on))].sort().reverse();
  return (
    <section aria-labelledby="other-figures">
      <h2 id="other-figures">Platform figures</h2>
      <div className="cards">
        {columns.map((c) => {
          const { value, day } = headline(c);
          return (
            <KpiCard
              key={c.key}
              label={c.label}
              value={value === null ? null : shownValue(value, c.info.unit, c.currency)}
              hint={value === null ? "choose one connection" : day ? `as of ${day}` : days.length === 1 ? `for ${days[0]} only` : `total of ${days.length} days`}
            />
          );
        })}
      </div>
      {download ? (
        <p className="table-tools">
          <button type="button" className="linkish" onClick={() => {
              saveText(otherCsv(columns, days, today, readTo), fileName, "text/csv; charset=utf-8");
              announce(`Saved ${fileName}`);
            }}>
            Download platform CSV
          </button>
        </p>
      ) : null}
      <WideTable label="Platform figures by day, scrollable" wrap="table-wrap days">
        <table>
          <thead>
            <tr>
              <th>Day</th>
              {columns.map((c) => (
                <th key={c.key}>{c.label}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {days.map((day) => (
              <tr key={day}>
                <th scope="row">
                  {day}
                  {dayNote(day, today, readTo) ? <span className="muted so-far"> {day === today ? "today, so far" : "not read in full"}</span> : null}
                </th>
                {columns.map((c) => {
                  const value = cell(c, day);
                  return value === null ? (
                    <td key={c.key} className="muted">
                      -
                    </td>
                  ) : (
                    <td key={c.key}>{shownValue(value, c.info.unit, c.currency)}</td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </WideTable>
    </section>
  );
}
