/** A month nobody can have figures for, and a draft order a supplier would refuse. */
import { describe, expect, it, vi } from "vitest";
import { GET } from "@/app/portal/[slug]/report/route";
import { supplierRules } from "@/components/PurchaseOrders";
import type { OrderView } from "@/lib/inventory/orders";

const made = vi.hoisted(() => ({ runExport: vi.fn() }));
vi.mock("@/lib/report/export", () => ({ runExport: made.runExport }));
vi.mock("@/lib/server/db", async (original) => ({ ...(await original<object>()), getDb: async () => ({}) }));
vi.mock("@/lib/server/portal-key", () => ({ portalKey: async () => ({ key: "aah_k", access: { ok: true } }) }));

const ask = () => GET(new Request("http://alpha.portal.test/report?month=2099-02&format=pdf"), { params: Promise.resolve({ slug: "alpha" }) });

describe("a report link for a month that has not started", () => {
  it("says there are no figures, and offers no retry that cannot work", async () => {
    made.runExport.mockResolvedValue({ ok: false, code: "invalid_input", message: "That month has not started.", fieldErrors: { month: ["has not started"] } });
    const answer = await ask();
    expect(answer.status).toBe(404);
    expect(await answer.text()).toContain("No figures are stored for that month.");
  });

  it("still says to try again when the export itself failed", async () => {
    made.runExport.mockResolvedValue({ ok: false, code: "failed", message: "The export failed. Try again." });
    expect((await ask()).status).toBe(503);
  });
});

describe("a draft against what the supplier takes", () => {
  const line = (ordered: number, moq?: number, packSize?: number): OrderView["lines"][number] => ({ id: 1, sku: "CAP-NVY", description: "Cap", ordered, received: 0, open: ordered, overReceived: false, unitCost: null, moq, packSize });

  it("names the line under the minimum or out of its packs, and nothing else", () => {
    expect(supplierRules([line(30, 60, 12)])).toBe("CAP-NVY: 30 is under the minimum of 60 and not in whole packs of 12.");
    expect(supplierRules([line(66, 60, 12)])).toBe("CAP-NVY: 66 is not in whole packs of 12.");
    expect(supplierRules([line(204, 60, 12), line(1)])).toBe("");
  });
});
