// @vitest-environment jsdom
import { act, createElement } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it, vi } from "vitest";
import { DisputesDue } from "@/components/DisputesDue";

const { disputes } = vi.hoisted(() => ({ disputes: vi.fn() }));
vi.mock("@/lib/api", () => ({ api: { disputes } }));

async function drawn(queue: { bucket: string; evidence_due_by: string | null }[] | Error): Promise<string> {
  if (queue instanceof Error) disputes.mockRejectedValueOnce(queue);
  else disputes.mockResolvedValueOnce({ queue });
  const box = document.body.appendChild(document.createElement("div"));
  const root = createRoot(box);
  await act(async () => root.render(createElement(DisputesDue, { apiKey: "test-key-0000000" })));
  await act(async () => new Promise((done) => setTimeout(done, 0)));
  const text = box.textContent ?? "";
  await act(async () => root.unmount());
  box.remove();
  return text;
}

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

describe("a dispute with a date to meet, on the dashboard", () => {
  it("is counted with the earliest date, and ones with time to spare are not", async () => {
    const text = await drawn([
      { bucket: "DUE_SOON", evidence_due_by: "2027-01-05T12:00:00Z" },
      { bucket: "OVERDUE", evidence_due_by: "2027-01-02T12:00:00Z" },
      { bucket: "ON_TRACK", evidence_due_by: "2027-01-01T12:00:00Z" },
    ]);
    expect(text).toContain("2 payment disputes need evidence now, the earliest was due Jan 2.");
    expect(text).toContain("Open Operations");
  });

  it("gives the first date ahead when none has passed", async () => {
    expect(await drawn([{ bucket: "DUE_SOON", evidence_due_by: "2027-01-05T12:00:00Z" }])).toContain("1 payment dispute needs evidence now, the first by Jan 5.");
  });

  it("says nothing when none is pressing, or when they cannot be read", async () => {
    expect(await drawn([{ bucket: "ON_TRACK", evidence_due_by: null }])).toBe("");
    expect(await drawn(new Error("403"))).toBe("");
  });
});
