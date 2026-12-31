// @vitest-environment jsdom
/** The twenty ninth review: the Tools panel says what to do at Dropbox and that a lone access token runs out, and a filed receipt is not called "Not filed". */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ReceiptsSection } from "@/components/operations/ReceiptsSection";
import { ToolsSection } from "@/components/operations/ToolsSection";

const server = vi.hoisted(() => ({ receipts: vi.fn(), tools: vi.fn() }));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...server } };
});

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;

const dropbox = {
  tool: "dropbox", label: "Dropbox", does: "watches a folder", steps: ["Make an app.", "Copy its keys."],
  link: { text: "Open the approval page", url: "https://vendor.invalid/authorize?client_id={value}&response_type=code", field: "app_key" },
  fields: [{ key: "app_key", label: "App key", secret: false, hint: "", optional: true }],
  connected: { account: "/receipts/inbox", problem: null, notice: "This connection holds only an access token.", hook_path: null, since: "2026-12-30T00:00:00Z" },
};
const receipt = (id: string, filed: string | null, problem: string) => ({
  id, name: `${id}.jpg`, source: "upload", status: "read", readable: true, vendor: null, receipt_date: null, currency: null, problems: [], filed_path: filed, filed_link: null,
  filing_problem: problem, fields: {},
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

const mount = async (node: React.ReactNode) => {
  await act(async () => root.render(node));
  await act(async () => new Promise((done) => setTimeout(done, 20)));
};

describe("connecting Dropbox", () => {
  it("lists the steps, says a lone access token runs out, and links the approval page once the app key is typed", async () => {
    server.tools.mockResolvedValue({ tools: [dropbox] });
    await mount(<ToolsSection onChanged={() => undefined} />);
    expect([...host.querySelectorAll("ol li")].map((li) => li.textContent)).toEqual(dropbox.steps);
    expect(host.textContent).toContain("This connection holds only an access token.");
    expect(host.querySelector("a")).toBeNull();
    const box = host.querySelector<HTMLInputElement>('input[name="app_key"]');
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set?.call(box, " abc&1 ");
      box?.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(host.querySelector("a")?.getAttribute("href")).toBe("https://vendor.invalid/authorize?client_id=abc%261&response_type=code");
  });
});

describe("a receipt with a filing problem", () => {
  it("is called not filed only when it is not", async () => {
    server.receipts.mockResolvedValue({ receipts: [receipt("a", null, "Dropbox could not be reached."), receipt("b", "/r/b", "The file is filed, but no shared link was made.")], skipped: [], older: false });
    await mount(<ReceiptsSection canRun={false} />);
    const said = [...host.querySelectorAll(".bad")].map((el) => el.textContent);
    expect(said).toEqual(["Not filed: Dropbox could not be reached.", "The file is filed, but no shared link was made."]);
  });
});
