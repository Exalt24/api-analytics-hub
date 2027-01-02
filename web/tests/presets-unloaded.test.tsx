// @vitest-environment jsdom
/**
 * A device that has never heard from the server knows nothing about the presets saved elsewhere. With the database down the panel read
 * "Everything is synced" and "No presets yet" while every sync request was answered 500.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PresetsPanel } from "@/components/PresetsPanel";
import { ReportsProvider, type ExportActions } from "@/components/ReportsProvider";

vi.mock("@/lib/replicache/client", async (original) => {
  const real = await original<typeof import("@/lib/replicache/client")>();
  // no IndexedDB and no server in a test: the store is kept in memory, and its requests go to the stand-in `fetch` below
  return {
    ...real,
    createPresetStore: (options: Parameters<typeof real.createPresetStore>[0]) =>
      real.createPresetStore({ ...options, kvStore: "mem", pullInterval: 50, device: `${Math.random()}`, pushURL: "http://presets.test/push", pullURL: "http://presets.test/pull" }),
  };
});

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;
let answer: () => Response;
const actions = {} as ExportActions;

const empty = (): Response => Response.json({ lastMutationIDChanges: {}, cookie: 1, patch: [] });
const broken = (): Response => Response.json({ error: "sync failed" }, { status: 500 });

beforeEach(() => {
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  vi.stubGlobal("indexedDB", {});
  vi.stubGlobal("fetch", async () => answer());
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
});

const open = async () => {
  await act(async () => root.render(
    <ReportsProvider actions={actions}>
      <PresetsPanel />
    </ReportsProvider>,
  ));
};
const until = async (check: () => void) => {
  await vi.waitFor(async () => {
    await act(async () => undefined);
    check();
  }, { timeout: 5_000 });
};
const status = () => host.querySelector('[data-testid="sync-status"]')?.textContent ?? "";

describe("saved presets when the server cannot be asked", () => {
  it("does not claim there are none, or that everything is synced", async () => {
    answer = broken;
    await open();
    await until(() => expect(status()).toContain("could not sync"));
    expect(host.textContent).not.toContain("Everything is synced.");
    expect(host.textContent).not.toContain("No presets yet.");
    expect(host.textContent).toContain("No presets are kept on this device. Any saved on others appear once it can sync.");
  });

  it("says there are none once the server has said so, and that the sync is back", async () => {
    answer = broken;
    await open();
    await until(() => expect(status()).toContain("could not sync"));
    answer = empty;
    await until(() => expect(status()).toBe("Everything is synced."));
    expect(host.textContent).toContain("No presets yet.");
  });

  it("does not claim anything before the first answer", async () => {
    let let_go: (r: Response) => void = () => undefined;
    const held = new Promise<Response>((resolve) => { let_go = resolve; });
    vi.stubGlobal("fetch", () => held);
    await open();
    expect(host.textContent).not.toContain("Everything is synced.");
    expect(host.textContent).not.toContain("No presets yet.");
    let_go(empty());
  });
});

describe("a preset refused for its name", () => {
  const save = async (name: string) => {
    const box = host.querySelector<HTMLInputElement>("#preset-name")!;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set?.call(box, name);
      box.dispatchEvent(new Event("input", { bubbles: true }));
    });
    const button = [...host.querySelectorAll("button")].find((b) => b.textContent === "Save preset")!;
    button.focus();
    await act(async () => button.click());
    return box;
  };

  it.each(["", "   ", "Month end"])("puts the keyboard in the name box after %j", async (name) => {
    answer = () => Response.json({ lastMutationIDChanges: {}, cookie: 1, patch: [{ op: "put", key: "preset/00000000-0000-4000-8000-000000000001", value: { id: "00000000-0000-4000-8000-000000000001", name: "Month end", format: "csv", includeSummary: false } }] });
    await open();
    await until(() => expect(host.textContent).toContain("Delete"));
    const box = await save(name);
    expect(host.querySelector('[role="alert"]')).not.toBeNull();
    expect(document.activeElement).toBe(box);
  });

  it("drops the refusal once the preset that held the name is deleted", async () => {
    answer = () => Response.json({ lastMutationIDChanges: {}, cookie: 1, patch: [{ op: "put", key: "preset/00000000-0000-4000-8000-000000000001", value: { id: "00000000-0000-4000-8000-000000000001", name: "Month end", format: "csv", includeSummary: false } }] });
    await open();
    await until(() => expect(host.textContent).toContain("Delete"));
    await save("Month end");
    expect(host.querySelector('[role="alert"]')?.textContent).toContain("already exists");
    const remove = [...host.querySelectorAll("button")].find((b) => b.textContent?.startsWith("Delete"))!;
    await act(async () => remove.click());
    await until(() => expect(host.textContent).not.toContain("already exists"));
  });
});
