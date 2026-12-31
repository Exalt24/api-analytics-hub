// @vitest-environment jsdom
/** Faults met with a keyboard in review round 19. The ones that need a real layout are in e2e/keyboard-layout.spec.ts. */
import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import { act } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it, vi } from "vitest";
import { FocusKeeper } from "@/components/FocusKeeper";
import { namedDocument, type SigningSummary } from "@/lib/esign";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const document_ = (id: string, sent: string, status: SigningSummary["status"]): SigningSummary => ({
  id, document_name: "contract.txt", document_sha256: "00", signer_name: "Dana", status, created_at: sent, expires_at: "2030-01-01T00:00:00Z",
});

describe("two documents of one name", () => {
  const first = document_("a", "2026-11-01T08:00:00Z", "pending");
  const second = document_("b", "2026-11-02T08:00:00Z", "pending");

  it("keep their numbers when one is signed and moves to the other list", () => {
    const signed = { ...first, status: "signed" as const };
    for (const all of [[first, second], [second, signed]]) {
      expect(namedDocument(first, all)).toBe("contract.txt (1 of 2)");
      expect(namedDocument(second, all)).toBe("contract.txt (2 of 2)");
    }
  });

  it("are not numbered when the name is one document's alone, or the document is not in the list", () => {
    expect(namedDocument(first, [first])).toBe("contract.txt");
    expect(namedDocument({ id: "z", document_name: "contract.txt" }, [first, second])).toBe("contract.txt");
  });
});

describe("a row removed from a table", () => {
  it("leaves the keyboard on the row that moved into its place, not on the heading", async () => {
    vi.useFakeTimers();
    const host = document.createElement("div");
    document.body.innerHTML = "";
    document.body.append(host);
    const root = createRoot(host);
    act(() => root.render(<FocusKeeper />));
    const section = document.createElement("section");
    section.innerHTML = `<h2>Shipments</h2><table><tbody>${[1001, 1003, 1004]
      .map((order) => `<tr data-focus-home><th data-focus-target>${order}</th><td><button id="remove-${order}">Remove</button></td></tr>`)
      .join("")}</tbody></table>`;
    document.body.append(section);
    const button = document.getElementById("remove-1003") as HTMLButtonElement;
    button.focus();
    button.closest("tr")?.remove();
    await act(async () => void (await vi.advanceTimersByTimeAsync(100)));
    expect(document.activeElement?.textContent).toBe("1004");
    act(() => root.unmount());
    vi.useRealTimers();
  });
});

/** Every `<label> ... </label>` in the source of the pages and components. */
const labels = ["app", "components"].flatMap((dir) =>
  readdirSync(dir, { recursive: true, encoding: "utf8" })
    .filter((f) => f.endsWith(".tsx"))
    .flatMap((f) => [...readFileSync(join(dir, f), "utf8").matchAll(/<label\b[\s\S]*?<\/label>/g)].map((m) => ({ path: join(dir, f), text: m[0] }))),
);

describe("a box's name", () => {
  it("holds no error: inside the label it is read as part of what the box is called", () => {
    expect(labels.length).toBeGreaterThan(20);
    expect(labels.filter((l) => /className="bad\b/.test(l.text)).map((l) => l.path)).toEqual([]);
  });
});
