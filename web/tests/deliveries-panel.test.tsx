// @vitest-environment jsdom
/** The store messages section of the dashboard. The server is a stand-in. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DeliveriesPanel } from "@/components/DeliveriesPanel";
import { ApiError, type StoreDelivery } from "@/lib/api";

const server = vi.hoisted(() => ({ storeDeliveries: vi.fn() }));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...server } };
});

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const row = (more: Partial<StoreDelivery>): StoreDelivery => ({ received_at: "2026-12-30T10:00:00+00:00", topic: "orders/paid", order_id: "1104", conversion: "sent", conversion_note: null, store: "dac-dev-store", ...more });

let host: HTMLDivElement;
let root: Root;

beforeEach(() => {
  server.storeDeliveries.mockReset();
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
});

const shown = async () => {
  await act(async () => root.render(<DeliveriesPanel />));
  await act(async () => undefined);
};

describe("store messages", () => {
  it("shows nothing until a store has sent something", async () => {
    server.storeDeliveries.mockResolvedValue({ deliveries: [] });
    await shown();
    expect(host.textContent).toBe("");
  });

  it("says what became of each sale report, with the reason when it was not sent", async () => {
    server.storeDeliveries.mockResolvedValue({
      deliveries: [row({}), row({ order_id: "1105", conversion: "skipped", conversion_note: "the visitor said no to tracking" }), row({ topic: "app/uninstalled", order_id: null, conversion: null })],
    });
    await shown();
    const lines = [...host.querySelectorAll("tbody tr")].map((tr) => [...tr.querySelectorAll("td")].map((td) => td.textContent));
    expect(lines).toEqual([
      ["dac-dev-store", "orders/paid", "1104", "Sent to Meta"],
      ["dac-dev-store", "orders/paid", "1105", "Not sentthe visitor said no to tracking"],
      ["dac-dev-store", "app/uninstalled", "-", "-"],
    ]);
  });

  it("says why when a check the reader asked for fails, and keeps what it had", async () => {
    server.storeDeliveries.mockResolvedValueOnce({ deliveries: [row({})] }).mockRejectedValueOnce(new ApiError(0, "The server took too long to answer. Try again."));
    await shown();
    await act(async () => host.querySelector("button")?.click());
    expect(host.querySelector('[role="alert"]')?.textContent).toContain("took too long");
    expect(host.querySelectorAll("tbody tr")).toHaveLength(1);
  });

  it("stays out of the way when the first read fails", async () => {
    server.storeDeliveries.mockRejectedValue(new ApiError(403, "not allowed"));
    await shown();
    expect(host.textContent).toBe("");
  });
});
