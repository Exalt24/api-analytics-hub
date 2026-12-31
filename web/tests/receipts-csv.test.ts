import { describe, expect, it } from "vitest";
import { receiptsCsv } from "@/components/operations/ReceiptsSection";
import type { ReceiptRow } from "@/lib/api";

const row = (over: Partial<ReceiptRow>, amounts: Record<string, string>): ReceiptRow =>
  ({
    id: "r",
    name: "taxi.png",
    source: "upload",
    fields: Object.fromEntries(Object.entries(amounts).map(([kind, amount]) => [kind, { amount }])),
    problems: [],
    status: "ok",
    filed_path: null,
    filed_link: null,
    filing_problem: null,
    vendor: null,
    receipt_date: null,
    currency: null,
    readable: true,
    created_at: "2026-12-31T00:00:00+00:00",
    ...over,
  }) as ReceiptRow;

describe("the receipts as a file for the books", () => {
  it("writes a row each and the totals of each currency, never adding one money to another", () => {
    const text = receiptsCsv([
      row({ vendor: "City Cabs, Ltd", receipt_date: "2026-12-01", currency: "USD", filed_path: "/receipts/filed/a.png" }, { SUBTOTAL: "80.00", DISCOUNT: "5.00", TAX: "6.00", TOTAL: "81.00" }),
      row({ currency: "USD", status: "confirmed" }, { TOTAL: "-1.50" }),
      row({ currency: "JPY", vendor: "=SUM(A1)" }, { TOTAL: "500" }),
    ]);
    expect(text.startsWith("\uFEFF")).toBe(true); // or a spreadsheet garbles accented names
    expect(text.slice(1).trimEnd().split("\r\n")).toEqual([
      "date,date_as_printed,paid_to,currency,subtotal,discount,tax,total,status,file_name,filed_at",
      '2026-12-01,2026-12-01,"City Cabs, Ltd",USD,80.00,5.00,6.00,81.00,Adds up,taxi.png,/receipts/filed/a.png',
      ",,,USD,,,,-1.50,Confirmed,taxi.png,",
      ",,'=SUM(A1),JPY,,,,500,Adds up,taxi.png,",
      "total,,,USD,80.00,5.00,6.00,79.50,,,",
      "total,,,JPY,0,0,0,500,,,",
    ]);
  });

  it("is in date order whatever way each date was printed, and adds three decimals", () => {
    const text = receiptsCsv([
      row({ currency: "KWD", receipt_date: "Jan 15, 2027" }, { TOTAL: "12.500" }),
      row({ currency: "KWD", receipt_date: "03/12/2026" }, { TOTAL: "7.25" }),
      row({ currency: "USD", receipt_date: "12/03/2026" }, { TOTAL: "1.00" }),
    ]);
    const lines = text.trimEnd().split("\r\n").slice(1);
    expect(lines.map((line) => line.split(",")[0]).slice(0, 3)).toEqual(["2026-12-03", "2026-12-03", "2027-01-15"]);
    expect(lines).toContain("total,,,KWD,0.000,0.000,0.000,19.750,,,");
  });
});