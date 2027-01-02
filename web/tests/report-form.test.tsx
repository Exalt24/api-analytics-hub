// @vitest-environment jsdom
/**
 * The export form as a person meets it: a file dropped or pasted, a refusal, progress, a retry, a stop, a stopped export, and
 * the form surviving a reload. The calls to the server and the upload request are stand-ins; no server and no store are involved.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ExportResult } from "@/components/ExportResult";
import { ReportForm } from "@/components/ReportForm";
import { ReportsProvider, useReports, type ExportActions } from "@/components/ReportsProvider";
import type { ExportActionResult } from "@/lib/report/action-types";

const actionMocks = vi.hoisted(() => ({ exportCsvAction: vi.fn(), exportXlsxAction: vi.fn(), exportPdfAction: vi.fn(), createUploadUrlAction: vi.fn() }));
vi.mock("@/app/reports/actions", () => actionMocks);

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
vi.stubGlobal(
  "ResizeObserver",
  class {
    observe(): void {}
    unobserve(): void {}
    disconnect(): void {}
  },
);

/** The upload request: it records what was sent and waits for the test to say how it went. */
class FakeXhr {
  static made: FakeXhr[] = [];
  upload: { onprogress?: (e: { lengthComputable: boolean; loaded: number; total: number }) => void } = {};
  status = 0;
  url = "";
  aborted = false;
  onload?: () => void;
  onerror?: () => void;
  onabort?: () => void;
  open(_method: string, url: string) {
    this.url = url;
  }
  setRequestHeader() {}
  send() {
    FakeXhr.made.push(this);
  }
  abort() {
    this.aborted = true;
    this.onabort?.();
  }
  finish(status: number) {
    this.status = status;
    this.onload?.();
  }
}

const NOW = new Date("2026-11-09T12:00:00Z");
const OK: ExportActionResult = { ok: true, filename: "report-2026-10.csv", mimeType: "text/csv", base64: "YQ==" };
const save = vi.fn();
const call = vi.fn(async (_raw: unknown): Promise<ExportActionResult> => OK);
const actions: ExportActions = { csv: call, xlsx: call, pdf: call };

let host: HTMLDivElement;
let root: Root;

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.localStorage.setItem("apiKey", "aah_stored_key_1");
  FakeXhr.made = [];
  save.mockClear();
  call.mockReset().mockImplementation(async () => OK);
  actionMocks.createUploadUrlAction.mockReset().mockImplementation(async () => ({ ok: true, url: "http://store.invalid/put", objectKey: "t/1/doc", headers: {}, expiresInSeconds: 300 }));
  vi.stubGlobal("XMLHttpRequest", FakeXhr);
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
});

function KeySwitch() {
  const r = useReports();
  return (
    <>
      <button data-testid="other-key" onClick={() => r.setTenantKey("aah_other_key_2")} />
      <button data-testid="sign-out" onClick={() => r.setTenantKey(null)} />
    </>
  );
}

async function mount(): Promise<void> {
  act(() =>
    root.render(
      <ReportsProvider actions={actions} save={save} now={NOW}>
        <ReportForm />
        <ExportResult />
        <KeySwitch />
      </ReportsProvider>,
    ),
  );
  await act(async () => undefined);
}

const csv = (name = "bank.csv") => new File(["a,b"], name, { type: "text/csv" });

/** A drop, a drag or a paste as the browser raises it: jsdom builds neither DataTransfer nor ClipboardEvent. */
async function fire(type: "drop" | "dragover" | "paste", files: File[]): Promise<Event> {
  const event = new Event(type, { bubbles: true, cancelable: true });
  const data = { files, types: files.length ? ["Files"] : ["text/plain"] };
  Object.defineProperty(event, type === "paste" ? "clipboardData" : "dataTransfer", { value: data });
  await act(async () => void document.body.dispatchEvent(event));
  return event;
}

const button = (text: string) => [...host.querySelectorAll("button")].find((b) => b.textContent === text);
const press = (text: string) => act(async () => button(text)?.click());

describe("attaching the source document", () => {
  it("takes a file dropped anywhere on the page, shows how much has gone, and attaches it", async () => {
    await mount();
    // the limits are said before a file is chosen
    expect(host.textContent).toContain("One PDF, CSV, Excel (.xlsx), PNG or JPEG file, up to 10 MB.");
    expect((await fire("dragover", [csv()])).defaultPrevented).toBe(true);
    expect(host.querySelector(".dropzone")?.className).toContain("over");
    expect((await fire("drop", [csv()])).defaultPrevented).toBe(true);
    expect(host.textContent).toContain("Uploading.");
    await act(async () => FakeXhr.made[0]?.upload.onprogress?.({ lengthComputable: true, loaded: 1024 * 1024, total: 2 * 1024 * 1024 }));
    expect(host.textContent).toContain("1.0 of 2.0 MB sent.");
    await act(async () => FakeXhr.made[0]?.finish(200));
    expect(host.textContent).toContain("Attached bank.csv.");
    await press("Remove file");
    expect(host.textContent).not.toContain("Attached bank.csv.");
  });

  it("takes a pasted screenshot, and leaves pasted text alone", async () => {
    await mount();
    expect((await fire("paste", [])).defaultPrevented).toBe(false);
    await fire("paste", [new File(["x"], "image.png", { type: "image/png" })]);
    await act(async () => FakeXhr.made[0]?.finish(200));
    expect(host.textContent).toContain("Attached image.png.");
  });

  it("leaves words copied with their picture to the box they are pasted into", async () => {
    await mount();
    const box = document.body.appendChild(document.createElement("input"));
    // a copied spreadsheet cell: the words and a picture of them
    const event = new Event("paste", { bubbles: true, cancelable: true });
    Object.defineProperty(event, "clipboardData", { value: { files: [new File(["x"], "image.png", { type: "image/png" })], types: ["text/plain", "Files"] } });
    await act(async () => void box.dispatchEvent(event));
    expect(event.defaultPrevented).toBe(false);
    expect(actionMocks.createUploadUrlAction).not.toHaveBeenCalled();
    box.remove();
  });

  it("says why a file is refused and sends nothing", async () => {
    await mount();
    await fire("drop", [csv("a.csv"), csv("b.csv")]);
    expect(host.querySelector('[role="alert"]')?.textContent).toContain("One file can be attached and 2 arrived.");
    expect(actionMocks.createUploadUrlAction).not.toHaveBeenCalled();
    expect(FakeXhr.made).toHaveLength(0);
  });

  it("offers to send a failed upload again, without choosing the file again", async () => {
    await mount();
    await fire("drop", [csv()]);
    await act(async () => FakeXhr.made[0]?.finish(500));
    expect(host.textContent).toContain("The upload failed. Try again.");
    await press("Try the upload again");
    await act(async () => FakeXhr.made[1]?.finish(200));
    expect(host.textContent).toContain("Attached bank.csv.");
    expect(host.textContent).not.toContain("The upload failed.");
  });

  it("says so when a second file arrives while one is still going, and does not send it", async () => {
    await mount();
    await fire("drop", [csv()]);
    await fire("drop", [csv("second.csv")]);
    expect(host.querySelector('[role="alert"]')?.textContent).toContain("Still busy, so that file was not added.");
    expect(FakeXhr.made).toHaveLength(1);
    await act(async () => FakeXhr.made[0]?.finish(200));
    expect(host.textContent).toContain("Attached bank.csv.");
  });

  it("stops an upload, and a late answer attaches nothing", async () => {
    await mount();
    await fire("drop", [csv()]);
    await press("Stop");
    expect(FakeXhr.made[0]?.aborted).toBe(true);
    expect(host.textContent).toContain("Upload stopped. No file is attached.");
    await act(async () => FakeXhr.made[0]?.finish(200));
    expect(host.textContent).not.toContain("Attached bank.csv.");
  });
});

describe("the export", () => {
  it("can be stopped, and the file that arrives afterwards is not saved", async () => {
    let release: (r: ExportActionResult) => void = () => undefined;
    call.mockImplementation(() => new Promise<ExportActionResult>((resolve) => (release = resolve)));
    await mount();
    await press("Export report");
    expect(host.textContent).toContain("Making the file.");
    await press("Stop");
    expect(host.textContent).toContain("Export stopped");
    expect(button("Export report")?.disabled).toBe(false);
    await act(async () => release(OK));
    expect(save).not.toHaveBeenCalled();
    expect(host.textContent).not.toContain("Saved report-2026-10.csv");
  });

  it("tells a person with a refused key what to do", async () => {
    call.mockImplementation(async () => ({ ok: false, code: "unauthorized", message: "invalid API key" }));
    await mount();
    await press("Export report");
    expect(host.textContent).toContain("invalid API key. Sign out above, then enter your key again.");
  });
});

describe("the form after a reload", () => {
  const monthValue = () => host.querySelector<HTMLInputElement>("#month")?.value;
  const type = (value: string) =>
    act(async () => {
      const input = host.querySelector<HTMLInputElement>("#month") as HTMLInputElement;
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set?.call(input, value);
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
  const reload = async () => {
    act(() => root.unmount());
    root = createRoot(host);
    await mount();
  };

  it("keeps the month and the attached file, and bounds the month to this one", async () => {
    await mount();
    expect(host.querySelector<HTMLInputElement>("#month")?.max).toBe(new Date().toISOString().slice(0, 7));
    await type("2026-03");
    await fire("drop", [csv()]);
    await act(async () => FakeXhr.made[0]?.finish(200));
    await reload();
    expect(monthValue()).toBe("2026-03");
    expect(host.textContent).toContain("Attached bank.csv.");
  });

  it("lets the attached file go when the key changes, since it belongs to the other account", async () => {
    await mount();
    await fire("drop", [csv()]);
    await act(async () => FakeXhr.made[0]?.finish(200));
    await act(async () => host.querySelector<HTMLElement>('[data-testid="other-key"]')?.click());
    expect(host.textContent).not.toContain("Attached bank.csv.");
  });

  it("ignores a kept value that is not a form", async () => {
    window.sessionStorage.setItem("reports-form", '{"month":1,"format":"docx"}');
    await mount();
    expect(monthValue()).toBe("2026-10");
  });
});

describe("the export button on the keyboard", () => {
  it("keeps the focus while the export runs and turns a second press away", async () => {
    let done: (r: ExportActionResult) => void = () => undefined;
    call.mockImplementation(() => new Promise((resolve) => (done = resolve)));
    await mount();
    const submit = host.querySelector<HTMLButtonElement>('button[type="submit"]');
    await act(async () => {
      submit?.focus();
      submit?.click();
    });
    expect([submit?.textContent, submit?.disabled, submit?.getAttribute("aria-disabled"), document.activeElement === submit]).toEqual(["Exporting", false, "true", true]);
    await act(async () => submit?.click());
    expect(call).toHaveBeenCalledTimes(1);
    await act(async () => done(OK));
    expect(submit?.getAttribute("aria-disabled")).toBeNull();
  });

  it("says what attaching a source document does", async () => {
    await mount();
    expect(host.textContent).toContain("The export names this file; what is inside it is not read or copied in.");
  });
});

describe("a sign out while something is on its way", () => {
  const signOut = () => act(async () => host.querySelector<HTMLButtonElement>('[data-testid="sign-out"]')?.click());
  const signIn = () => act(async () => host.querySelector<HTMLButtonElement>('[data-testid="other-key"]')?.click());

  it("saves no report that arrives afterwards", async () => {
    let release: (result: ExportActionResult) => void = () => undefined;
    call.mockImplementation(() => new Promise<ExportActionResult>((resolve) => (release = resolve)));
    await mount();
    await press("Export report");
    await signOut();
    await act(async () => release(OK));
    expect(save).not.toHaveBeenCalled();
    expect(host.textContent).not.toContain("report-2026-10.csv");
    expect(button("Export report")).toBeDefined();
  });

  it("attaches no file that arrives afterwards, not even under the next key", async () => {
    await mount();
    await fire("drop", [csv()]);
    await signOut();
    await act(async () => FakeXhr.made[0]?.finish(200));
    await signIn();
    expect(host.textContent).not.toContain("Attached bank.csv.");
    expect(host.textContent).not.toContain("Uploading.");
  });
});

describe("a file added while the month is missing or mistyped", () => {
  const month = () => host.querySelector<HTMLInputElement>("#month") as HTMLInputElement;
  const setMonth = (value: string) =>
    act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set?.call(month(), value);
      month().dispatchEvent(new Event("input", { bubbles: true }));
    });

  it("is told to choose the month, on the Month box, and goes once the month is there", async () => {
    await mount();
    await setMonth("");
    await fire("drop", [csv()]);
    expect(actionMocks.createUploadUrlAction).not.toHaveBeenCalled();
    expect(month().getAttribute("aria-invalid")).toBe("true");
    expect(document.activeElement).toBe(month());
    expect(host.textContent).toContain("Choose the month first.");
    expect(host.textContent).toContain("bank.csv is not attached yet.");
    expect(host.textContent).not.toContain("not valid");
    await setMonth("2026-10");
    expect(host.textContent).not.toContain("Choose the month first.");
    expect(month().getAttribute("aria-invalid")).toBe("false");
    await press("Try the upload again");
    await act(async () => FakeXhr.made[0]?.finish(200));
    expect(host.textContent).toContain("Attached bank.csv.");
  });

  it("writes the form of a month beside the box where the browser has no month picker", async () => {
    await mount();
    expect(host.querySelector("#month-limit")?.textContent).toBe("Any month up to this one.");
    act(() => root.unmount());
    root = createRoot(host);
    const kind = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "type") as PropertyDescriptor;
    // Firefox and Safari on a computer answer "text" for a month box
    Object.defineProperty(HTMLInputElement.prototype, "type", { ...kind, get() {
      const real = kind.get?.call(this) as string;
      return real === "month" ? "text" : real;
    } });
    try {
      await mount();
      expect(host.querySelector("#month-limit")?.textContent).toBe("Type the year and month, like 2026-10. Any month up to this one.");
    } finally {
      Object.defineProperty(HTMLInputElement.prototype, "type", kind);
    }
  });
});

describe("an export pressed while a file is uploading", () => {
  it("is answered, and nothing is exported", async () => {
    await mount();
    await fire("drop", [csv()]);
    await act(async () => host.querySelector("form")!.requestSubmit());
    expect(call).not.toHaveBeenCalled();
    expect(host.textContent).toContain("That press was not taken");
  });
});

describe("a press on the form while it is busy", () => {
  it("is answered at the file box while a file uploads", async () => {
    await mount();
    await fire("drop", [csv()]);
    await act(async () => host.querySelector<HTMLInputElement>('input[type="file"]')!.click());
    expect(host.textContent).toContain("a file cannot be chosen yet");
  });

  it("is answered at the summary switch while a report is made", async () => {
    call.mockImplementation(() => new Promise<ExportActionResult>(() => undefined));
    await mount();
    await act(async () => host.querySelector("form")!.requestSubmit());
    await act(async () => host.querySelector("form")!.requestSubmit());
    expect(host.textContent).not.toContain("That press was not taken");
    await act(async () => host.querySelector<HTMLElement>("#includeSummary")!.click());
    expect(host.textContent).toContain("That press was not taken");
    expect(call).toHaveBeenCalledTimes(1);
  });
});
