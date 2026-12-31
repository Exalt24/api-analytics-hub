// @vitest-environment jsdom
/** The thirteenth keyboard review: two receipts of one file name are told apart, and a preset refused twice is said twice. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ReceiptsSection } from "@/components/operations/ReceiptsSection";

const server = vi.hoisted(() => ({ receipts: vi.fn() }));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...server } };
});

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;
const receipt = (id: string, total?: string) => ({
  id, name: "image.jpg", source: "upload", status: "needs_review", readable: false, vendor: null, receipt_date: null, currency: null, problems: [], filed_path: `/r/${id}`, filed_link: "https://x.invalid/f",
  filing_problem: null, fields: total ? { TOTAL: { amount: total, confidence: 99 } } : {},
});

beforeEach(() => {
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
});

describe("receipts with one file name", () => {
  it("name every control apart", async () => {
    server.receipts.mockResolvedValue({ receipts: [receipt("a", "12.00"), receipt("b")], skipped: [], older: false });
    await act(async () => root.render(<ReceiptsSection canRun />));
    await act(async () => new Promise((done) => setTimeout(done, 20)));
    const names = [...host.querySelectorAll("summary, a, button")].map((el) => el.getAttribute("aria-label")).filter((label): label is string => !!label);
    expect(names.length).toBeGreaterThan(5);
    expect(new Set(names).size).toBe(names.length);
    expect(names).toContain("Remove image.jpg (1 of 2, 12.00)");
    expect(names).toContain("Remove image.jpg (2 of 2)");
  });
});