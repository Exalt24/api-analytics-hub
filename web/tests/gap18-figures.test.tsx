// @vitest-environment jsdom
/** Conversions in the files, and one day of a platform's figures said as that day. */
import { act } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it } from "vitest";
import { OtherFigures } from "@/components/OtherFigures";
import type { KpiPoint, MetricInfo } from "@/lib/api";
import { displayAmount, plainAmount } from "@/lib/report/format";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

describe("conversions in an exported file", () => {
  it("reads thousandths as the count they are", () => {
    expect([14000n, 14500n, 14005n, 0n, -2500n].map((v) => plainAmount(v, "milli_count", null))).toEqual(["14", "14.5", "14.005", "0", "-2.5"]);
    expect(displayAmount(1234500000n, "milli_count", null)).toBe("1,234,500");
  });
});

describe("a platform figure held for one day", () => {
  it("names the day instead of a total of days", async () => {
    const catalog: Record<string, MetricInfo> = { ad_spend: { label: "Ad spend", unit: "minor_currency", kind: "delta" } };
    const points: KpiPoint[] = [{ observed_on: "2026-10-31", metric_key: "ad_spend", value_numeric: 4100, currency: "USD" }];
    const box = document.createElement("div");
    const root = createRoot(box);
    await act(async () => root.render(<OtherFigures points={points} catalog={catalog} fileName="x.csv" />));
    expect(box.textContent).toContain("for 2026-10-31 only");
    expect(box.textContent).not.toContain("1 days");
    act(() => root.unmount());
  });
});
