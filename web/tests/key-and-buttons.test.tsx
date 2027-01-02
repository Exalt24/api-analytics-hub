// @vitest-environment jsdom
/**
 * The key bar and the buttons as a person on the keyboard or with a viewer key meets them: what is claimed of a saved key, where the focus goes when the control
 * that was pressed is gone, a busy button that keeps its place, what Sync now says for one connection or several, the waiting line, what is read out, and the page for a wrong address.
 * The server is a stand-in.
 */
import { act, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import NotFound from "@/app/not-found";
import { FocusKeeper } from "@/components/FocusKeeper";
import { KeyGate } from "@/components/KeyGate";
import { POLL_LIMIT, POLL_MS, SyncButton } from "@/components/SyncButton";
import { Waiting } from "@/components/Waiting";
import { WindowPicker } from "@/components/WindowPicker";
import { mayWrite, useAccount, type Account } from "@/lib/account";
import { ApiError, type SyncRun } from "@/lib/api";
import { call } from "@/lib/call";
import { KEY_REFUSED } from "@/lib/key-refused";

const sync = vi.hoisted(() => vi.fn());
const runs = vi.hoisted(() => vi.fn());
const me = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, syncNow: sync, runs, me } };
});
const request = vi.hoisted(() => ({ host: "localhost" }));
vi.mock("next/headers", () => ({ headers: async () => new Headers({ host: request.host }) }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;

beforeEach(() => {
  window.localStorage.clear();
  sync.mockReset();
  me.mockReset();
  me.mockResolvedValue({ role: "admin" });
  // the standing live region the layout puts on every page
  const announcer = document.createElement("div");
  announcer.id = "announcer";
  announcer.setAttribute("aria-live", "polite");
  host = document.createElement("div");
  document.body.append(announcer, host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  document.getElementById("announcer")?.remove();
  vi.useRealTimers();
});

const mount = async (node: React.ReactNode) => act(async () => root.render(node));
const button = (name: string) => [...host.querySelectorAll("button")].find((b) => b.textContent === name);
const press = async (name: string) =>
  act(async () => {
    button(name)?.focus();
    button(name)?.click();
  });
const typeKey = async (value: string) =>
  act(async () => {
    const input = host.querySelector<HTMLInputElement>('input[aria-label="API key"]');
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set?.call(input, value);
    input?.dispatchEvent(new Event("input", { bubbles: true }));
  });

/** The key bar the way a page uses it: the key it hands over is checked, and the answer is shown. */
function Bar({ check }: { check: (key: string) => Promise<Account> }) {
  const [key, setKey] = useState<string | null>(window.localStorage.getItem("apiKey"));
  const account = useAccount(key, check);
  return (
    <>
      <KeyGate onSet={setKey} next="Read." account={account} readOnly="A viewer key cannot start a sync." />
      <p data-testid="write">{mayWrite(account) ? "write" : "read"}</p>
    </>
  );
}

describe("the key bar says what the server said of the key", () => {
  const cases: [string, () => Promise<Account>, string, string][] = [
    ["an accepted key", async () => ({ state: "ok", role: "operator" }), "Signed in with an API key.Your role: operator.", "write"],
    ["a viewer key", async () => ({ state: "ok", role: "viewer" }), "Your role: viewer.", "read"],
    ["a refused key", async () => ({ state: "refused" }), "The saved API key was not accepted.", "read"],
    [
      "a server that cannot be asked",
      async () => {
        throw new Error("down");
      },
      "It could not be checked yet.",
      "write",
    ],
  ];
  it.each(cases)("%s", async (_name, check, words, write) => {
    window.localStorage.setItem("apiKey", "aah_stored_key_1");
    await mount(<Bar check={check} />);
    expect(host.textContent).toContain(words);
    if (!words.startsWith("Signed in") && !words.startsWith("Your role")) expect(host.textContent).not.toContain("Signed in");
    expect(host.querySelector('[data-testid="write"]')?.textContent).toBe(write);
    expect(host.textContent?.includes("A viewer key cannot start a sync.")).toBe(_name === "a viewer key");
  });

  it("moves the focus to what replaced the control that was pressed, and leaves it alone on load", async () => {
    await mount(<Bar check={async () => ({ state: "ok", role: "admin" })} />);
    expect(document.activeElement).toBe(document.body);
    await typeKey("aah_typed_key_1");
    await press("Use key");
    // on the words that say the key was taken: a Space or Enter meant to scroll must not land on Sign out
    expect(document.activeElement?.textContent).toBe("Signed in with an API key.");
    expect(document.activeElement?.tagName).toBe("SPAN");
    await press("Sign out");
    expect(document.activeElement).toBe(host.querySelector('input[aria-label="API key"]'));
  });
});

describe("a second key the server refuses", () => {
  const check = async (key: string): Promise<Account> => (key === "aah_good_key_1" ? { state: "ok", role: "admin", name: "Alpha Outfitters", slug: "alpha" } : { state: "refused" });

  it("does not take the place of the one that works", async () => {
    window.localStorage.setItem("apiKey", "aah_good_key_1");
    await mount(<Bar check={check} />);
    await press("Add another key");
    await typeKey("aah_wrong_key_1");
    await press("Use key");
    await act(async () => undefined);
    expect(window.localStorage.getItem("apiKey")).toBe("aah_good_key_1");
    expect(host.textContent).toContain("That key was not accepted, so you are still signed in to Alpha Outfitters.");
    expect(host.textContent).toContain("Signed in with an API key.");
    // the box that opens again carries nothing of the key that was refused
    await press("Add another key");
    expect(host.textContent).not.toContain("That key was not accepted");
    expect(host.querySelector('input[aria-label="API key"]')?.getAttribute("aria-invalid")).toBeNull();
  });

  /** The page's side of the bar: every key it was given to read with. */
  function Given({ given }: { given: (key: string | null) => void }) {
    const [key, setKey] = useState<string | null>(window.localStorage.getItem("apiKey"));
    const account = useAccount(key, check);
    return (
      <KeyGate
        onSet={(next) => {
          given(next);
          setKey(next);
        }}
        next="Read."
        account={account}
      />
    );
  }

  async function second(answer: () => Promise<unknown>) {
    window.localStorage.setItem("apiKey", "aah_good_key_1");
    me.mockImplementation(answer);
    const given = vi.fn();
    await mount(<Given given={given} />);
    await press("Add another key");
    await typeKey("aah_wrong_key_1");
    await press("Use key");
    await act(async () => undefined);
    return given;
  }

  it("is never given to the page, which would read with it and say to sign out", async () => {
    const given = await second(async () => {
      throw new ApiError(401, "invalid API key");
    });
    expect(me).toHaveBeenCalledWith("aah_wrong_key_1");
    expect(given).not.toHaveBeenCalled();
    expect(window.localStorage.getItem("apiKey")).toBe("aah_good_key_1");
    expect(host.textContent).toContain("That key was not accepted, so you are still signed in to Alpha Outfitters.");
    expect(host.textContent).not.toMatch(/sign out,|sign out above/i);
  });

  it("is taken when the server cannot be asked, since nothing has refused it", async () => {
    const given = await second(async () => {
      throw new ApiError(503, "down");
    });
    expect(given).toHaveBeenCalledWith("aah_wrong_key_1");
  });

  it("is dropped when the person keeps the current key while it is being asked about", async () => {
    let accept: (value: unknown) => void = () => undefined;
    const given = await second(() => new Promise((done) => (accept = done)));
    expect(host.textContent).toContain("Checking the key.");
    await press("Keep the current key");
    await act(async () => accept({ role: "admin" }));
    expect(given).not.toHaveBeenCalled();
    expect(window.localStorage.getItem("apiKey")).toBe("aah_good_key_1");
  });

  it("stays shown in the Client box while it is asked about, so the arrows can move past it", async () => {
    const kept = ["Alpha Outfitters", "Bravo", "Cedar"].map((name, i) => ({ key: i ? `aah_client_key_${i}` : "aah_good_key_1", name, slug: name, role: "admin" }));
    window.localStorage.setItem("apiClients", JSON.stringify(kept));
    window.localStorage.setItem("apiKey", "aah_good_key_1");
    me.mockImplementation(() => new Promise(() => undefined));
    await mount(<Given given={vi.fn()} />);
    const choose = host.querySelector<HTMLSelectElement>(".keybar select") as HTMLSelectElement;
    await act(async () => {
      choose.value = "aah_client_key_1";
      choose.dispatchEvent(new Event("change", { bubbles: true }));
    });
    expect(choose.value).toBe("aah_client_key_1");
  });

  it("leaves a kept account to choose when the saved key is refused", async () => {
    window.localStorage.setItem("apiClients", JSON.stringify([{ key: "aah_good_key_1", name: "Alpha Outfitters", slug: "alpha", role: "admin" }]));
    window.localStorage.setItem("apiKey", "aah_wrong_key_1");
    await mount(<Bar check={check} />);
    await act(async () => undefined);
    const choose = host.querySelector<HTMLSelectElement>(".keybar select") as HTMLSelectElement;
    expect([...choose.options].map((o) => o.textContent)).toEqual(["Choose a client", "Alpha Outfitters (admin)"]);
  });
});

describe("a key revoked while the page is open", () => {
  it("is asked about again once a request is refused for it, and the bar says it is not accepted", async () => {
    window.localStorage.setItem("apiKey", "aah_stored_key_1");
    let revoked = false;
    await mount(<Bar check={async () => (revoked ? { state: "refused" } : { state: "ok", role: "operator" })} />);
    expect(host.textContent).toContain("Your role: operator.");
    revoked = true;
    await act(async () => void window.dispatchEvent(new Event(KEY_REFUSED)));
    await act(async () => undefined);
    expect(host.textContent).toContain("The saved API key was not accepted.");
    expect(host.textContent).not.toContain("Your role: operator.");
  });

  it("is noticed on any refused request, from the API or from this app's server, and never by the key check itself", async () => {
    const heard = vi.fn();
    window.addEventListener(KEY_REFUSED, heard);
    try {
      vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ detail: "invalid credentials" }), { status: 401 })));
      const { api: real } = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
      await expect(real.me()).rejects.toThrow();
      expect(heard).not.toHaveBeenCalled();
      await expect(real.signing()).rejects.toThrow();
      expect(heard).toHaveBeenCalledTimes(1);
      vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ ok: false, code: "unauthorized", message: "no" }), { status: 200 })));
      await call("loadPlan", {});
      expect(heard).toHaveBeenCalledTimes(2);
    } finally {
      window.removeEventListener(KEY_REFUSED, heard);
      vi.unstubAllGlobals();
    }
  });
});

describe("what is read out, and whose figures these are", () => {
  it("names the account the key belongs to", async () => {
    window.localStorage.setItem("apiKey", "aah_stored_key_1");
    await mount(<Bar check={async () => ({ state: "ok", role: "admin", name: "Alpha Outfitters" })} />);
    expect(host.textContent).toContain("Account: Alpha Outfitters.");
  });

  it("says a refused key in the region that was already on the page", async () => {
    vi.useFakeTimers();
    const region = document.getElementById("announcer");
    window.localStorage.setItem("apiKey", "aah_stored_key_1");
    await mount(<Bar check={async () => ({ state: "refused" })} />);
    await act(async () => vi.advanceTimersByTimeAsync(100));
    expect(region?.textContent).toBe("The saved API key was not accepted.");
  });
});

describe("a control that takes itself off the page", () => {
  function Removes({ target }: { target?: boolean }) {
    const [there, setThere] = useState(true);
    return (
      <main>
        <FocusKeeper />
        <h1>Page</h1>
        <section>
          <h2>Files</h2>
          <div data-focus-home={target || undefined}>
            {target ? <input data-focus-target aria-label="File" /> : null}
            {there ? (
              <button type="button" onClick={() => setThere(false)}>
                Remove file
              </button>
            ) : null}
          </div>
        </section>
      </main>
    );
  }
  const settle = () => act(async () => vi.advanceTimersByTimeAsync(200));

  it.each([
    ["the control its region names", true, "INPUT"],
    ["the heading of its section", false, "H2"],
  ])("leaves the focus on %s", async (_name, target, tag) => {
    vi.useFakeTimers();
    await mount(<Removes target={target} />);
    await press("Remove file");
    await settle();
    expect(button("Remove file")).toBeUndefined();
    expect(document.activeElement?.tagName).toBe(tag);
  });

  it("leaves a person alone who moved away from a control that is still there", async () => {
    vi.useFakeTimers();
    await mount(<Removes />);
    button("Remove file")?.focus();
    button("Remove file")?.blur();
    host.querySelector("h1")?.append(" ");
    await settle();
    expect(document.activeElement).toBe(document.body);
  });
});

describe("Sync now", () => {
  const two = [
    { id: "c1", name: "north.example" },
    { id: "c2", name: "south.example" },
  ];
  const asked = "2026-12-30T10:00:00+00:00";
  const queued = { accepted: true, queued_at: asked };
  const run = (status: string, over: object = {}) => ({ id: "r1", started_at: "2026-12-30T10:00:01+00:00", status, error_code: null, error_detail: null, ...over });
  const said = () => host.querySelector('[role="status"]')?.textContent;
  const look = async (times = 1) => {
    for (let i = 0; i < times; i += 1) await act(async () => vi.advanceTimersByTimeAsync(POLL_MS));
  };
  const button_ = (targets: typeof two, finished = vi.fn(), scope = "") => <SyncButton targets={targets} days={30} scope={scope} onFinished={finished} />;

  beforeEach(() => {
    vi.useFakeTimers();
    runs.mockReset();
  });

  it("waits for a run the log already shows as going, as after a reload, and then says how it went", async () => {
    sync.mockReset();
    runs.mockResolvedValue({ runs: [run("failed", { connection_id: "c1" })] });
    const finished = vi.fn();
    const going = [run("running", { connection_id: "c1" }) as unknown as SyncRun];
    await mount(<SyncButton targets={two.slice(0, 1)} days={30} onFinished={finished} running={going} />);
    expect([said(), button("Syncing...")?.getAttribute("aria-disabled")]).toEqual(["Syncing. The figures update here when it is done.", "true"]);
    await look();
    expect(said()).toContain("The sync of north.example failed.");
    expect([finished.mock.calls.length, sync.mock.calls.length, button("Sync now")?.getAttribute("aria-disabled") ?? null]).toEqual([1, 0, null]);
  });

  it("stays busy while the run goes, then loads the figures and says it is done", async () => {
    sync.mockResolvedValue(queued);
    runs.mockResolvedValueOnce({ runs: [] }).mockResolvedValueOnce({ runs: [run("running")] }).mockResolvedValue({ runs: [run("succeeded")] });
    const finished = vi.fn();
    await mount(button_(two.slice(0, 1), finished));
    await press("Sync now");
    await look(2);
    expect([said(), button("Syncing...")?.getAttribute("aria-disabled"), finished.mock.calls.length]).toEqual(["Syncing. The figures update here when it is done.", "true", 0]);
    await look();
    expect([said(), finished.mock.calls.length, button("Sync now")?.getAttribute("aria-disabled") ?? null]).toEqual(["Updated just now.", 1, null]);
  });

  it("says that it failed and why, in words a person can act on, and never takes an earlier run for this one", async () => {
    sync.mockResolvedValue(queued);
    const earlier = run("succeeded", { id: "r0", started_at: "2026-12-30T09:00:00+00:00" });
    runs
      .mockResolvedValueOnce({ runs: [earlier] })
      .mockResolvedValue({ runs: [run("failed", { error_code: "rate_limited", error_detail: "transport failure: ConnectError" }), earlier] });
    await mount(button_(two.slice(0, 1)));
    await press("Sync now");
    await look();
    expect(said()).toContain("Syncing.");
    await look();
    expect(said()).toBe("The sync of north.example failed. The store could not be reached. Try again in a few minutes, or ask an admin to check the store address on the Access page.");
  });

  it("syncs every connection when all are chosen, and names the one that failed beside the one that did not", async () => {
    sync.mockResolvedValue(queued);
    runs.mockImplementation(async (id: string) => ({ runs: [id === "c1" ? run("succeeded") : run("failed", { error_code: "auth_expired", error_detail: "access token rejected" })] }));
    await mount(button_(two));
    await press("Sync all now");
    await look();
    expect(sync.mock.calls).toEqual([
      ["c1", 30],
      ["c2", 30],
    ]);
    expect(said()).toBe("The sync of south.example failed. The store did not accept the access token. An admin can replace the token on the Access page. Details: access token rejected. The rest is updated.");
  });

  it("names the connection it could not start, with the server's reason", async () => {
    sync.mockImplementation(async (id: string) => {
      if (id === "c2") throw new ApiError(409, "This connection is not active, so nothing was started.");
      return queued;
    });
    runs.mockResolvedValue({ runs: [run("succeeded")] });
    await mount(button_(two));
    await press("Sync all now");
    await look();
    expect(said()).toBe("Updated just now. Not started. south.example: This connection is not active, so nothing was started.");
  });

  it("waits for a sync that was already going", async () => {
    sync.mockRejectedValue(new ApiError(409, "A sync of this connection is already running."));
    const going = run("running", { id: "other", started_at: "2026-12-30T09:59:00+00:00" });
    runs.mockResolvedValueOnce({ runs: [going] }).mockResolvedValue({ runs: [{ ...going, status: "succeeded" }] });
    const finished = vi.fn();
    await mount(button_(two.slice(0, 1), finished));
    await press("Sync now");
    await look(2);
    expect([said(), finished.mock.calls.length]).toEqual(["Updated just now.", 1]);
  });

  it("stops waiting in the end and offers to load the figures later", async () => {
    sync.mockResolvedValue(queued);
    runs.mockResolvedValue({ runs: [run("running")] });
    const finished = vi.fn();
    await mount(button_(two.slice(0, 1), finished));
    await press("Sync now");
    await look(POLL_LIMIT);
    expect(said()).toBe("Still syncing. Press Reload figures in a few minutes.");
    await press("Reload figures");
    expect(finished).toHaveBeenCalledTimes(2);
  });

  it("takes its answer down when another connection is chosen", async () => {
    sync.mockResolvedValue(queued);
    runs.mockResolvedValue({ runs: [run("succeeded")] });
    await mount(button_(two.slice(0, 1), vi.fn(), "c1"));
    await press("Sync now");
    await look();
    expect(said()).toBe("Updated just now.");
    await mount(button_(two.slice(1), vi.fn(), "c2"));
    expect(said()).toBe("");
  });

  it("keeps the focus while it works, turns a second press away, and announces into a region that was already there", async () => {
    let done: (v: unknown) => void = () => undefined;
    sync.mockImplementation(() => new Promise((resolve) => (done = resolve)));
    runs.mockResolvedValue({ runs: [run("succeeded")] });
    await mount(button_(two.slice(0, 1)));
    const region = host.querySelector('[role="status"]');
    expect(region?.textContent).toBe("");
    await press("Sync now");
    const busy = button("Syncing...");
    expect([busy?.disabled, busy?.getAttribute("aria-disabled"), document.activeElement === busy]).toEqual([false, "true", true]);
    await press("Syncing...");
    expect(sync).toHaveBeenCalledTimes(1);
    await act(async () => done(queued));
    expect(host.querySelector('[role="status"]')).toBe(region);
    expect(region?.textContent).toContain("Syncing.");
  });
});

describe("the date range and the waiting line", () => {
  it("keeps the pressed range button focusable while the figures load, and ignores presses", async () => {
    const change = vi.fn();
    await mount(<WindowPicker value={7} options={[7, 30]} onChange={change} disabled />);
    await press("30 days");
    expect([button("30 days")?.disabled, button("30 days")?.getAttribute("aria-disabled"), document.activeElement === button("30 days"), change.mock.calls.length]).toEqual([false, "true", true, 0]);
  });

  it("announces that it is still working once, and keeps the running count out of the announcement", async () => {
    vi.useFakeTimers();
    const region = document.getElementById("announcer");
    await mount(<Waiting what="Making the file" />);
    // the words arrive in a region that was on the page before the waiting line was
    const live = () => region?.textContent;
    await act(async () => vi.advanceTimersByTime(2100));
    // the effect that speaks runs when the tick above is drawn, and the region is filled a moment after that
    await act(async () => vi.advanceTimersByTime(60));
    const first = live();
    await act(async () => vi.advanceTimersByTime(5000));
    expect(first).toBe("Making the file. Still working");
    expect(live()).toBe(first);
    expect(host.textContent).toContain("7 s.");
  });

  it.each([
    ["done", false, "Done."],
    ["a failure now on the page", true, "Making the file. Still working"],
  ])("says how long work ended: %s", async (_name, failed, heard) => {
    vi.useFakeTimers();
    const region = document.getElementById("announcer");
    function Work() {
      const [state, setState] = useState("working");
      return (
        <>
          {state === "working" ? <Waiting what="Making the file" /> : null}
          {state === "ended" && failed ? <p role="alert">The file could not be made.</p> : null}
          <button type="button" onClick={() => setState("ended")}>
            End
          </button>
        </>
      );
    }
    await mount(<Work />);
    await act(async () => vi.advanceTimersByTime(2100));
    await act(async () => vi.advanceTimersByTime(60));
    await act(async () => host.querySelector("button")!.click());
    await act(async () => vi.advanceTimersByTime(60));
    expect(region?.textContent).toBe(heard);
  });
});

describe("a wrong address", () => {
  it("offers the three pages", async () => {
    request.host = "localhost:3000";
    const html = renderToStaticMarkup(await NotFound());
    expect(html).toContain('href="/"');
    expect(html).toContain('href="/inventory"');
    expect(html).toContain('href="/reports"');
  });

  it("on a client portal's host offers that portal and nothing of the agency's", async () => {
    vi.stubEnv("PORTAL_BASE_DOMAIN", "portal.example.com");
    request.host = "alpha.portal.example.com";
    const html = renderToStaticMarkup(await NotFound());
    vi.unstubAllEnvs();
    expect(html).toContain('href="/"');
    expect(html).not.toContain("/inventory");
    expect(html).not.toContain("/reports");
  });
});

describe("a key that was not pasted whole", () => {
  const box = () => host.querySelector<HTMLInputElement>('input[aria-label="API key"]') as HTMLInputElement;
  const said = () => host.querySelector(`#${box().getAttribute("aria-describedby")}`)?.textContent;

  it.each([
    ["aah_", "That key is too short. Paste all of it, at least 8 characters."],
    ["aah_admin_k\u2026", "That key was not accepted. Paste the whole key again."],
  ])("marks and describes its box: %s", async (typed, words) => {
    await mount(<Bar check={async () => ({ state: "ok", role: "admin" })} />);
    await typeKey(typed);
    await press("Use key");
    expect([box().getAttribute("aria-invalid"), said(), document.activeElement === box()]).toEqual(["true", words, true]);
    expect(window.localStorage.getItem("apiKey")).toBeNull();
  });

  it("loses the characters that cannot be seen", async () => {
    await mount(<Bar check={async () => ({ state: "ok", role: "admin" })} />);
    await typeKey("\ufeffaah_admin_key_1\u200b");
    await press("Use key");
    expect(window.localStorage.getItem("apiKey")).toBe("aah_admin_key_1");
  });
});
