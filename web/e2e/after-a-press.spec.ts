// OBSERVE-OK: a Playwright test; every action is followed by an assertion on what the page shows.
/**
 * What is pressed, and what it brings, stay on the screen when the page grows or shrinks around them. jsdom has no sizes, so these need a
 * real layout.
 */
import { expect, test, type Page, type Route } from "@playwright/test";
import { KEY_A_OPERATOR } from "../tests/fixtures";
import { planRunsAgain } from "./plan";

const API = "http://127.0.0.1:8000/api";
const CORS = { "access-control-allow-origin": "*", "access-control-allow-headers": "*", "access-control-allow-methods": "GET,POST,OPTIONS" };

async function stub(page: Page, answer: (path: string, method: string, url: URL) => unknown): Promise<void> {
  await page.route(`${API}/**`, async (route: Route) => {
    const method = route.request().method();
    if (method === "OPTIONS") return route.fulfill({ status: 204, headers: CORS });
    const url = new URL(route.request().url());
    const body = answer(url.pathname.slice("/api/".length), method, url);
    await route.fulfill({ status: body === undefined ? 404 : 200, headers: CORS, contentType: "application/json", body: JSON.stringify(body ?? { detail: "not found" }) });
  });
}

async function signIn(page: Page, key: string): Promise<void> {
  await page.getByLabel("API key").fill(key);
  await page.getByLabel("API key").press("Enter");
}

const text = (n: number, to: string) => ({ key: `k${n}`, from_number: "+15550000000", to_number: to, body: `Message ${n}`, segments: 1, state: "delivered", detail: "", created_at: "2026-12-30T10:00:00Z" });
const consent = (to: string) => ({ recipient: to, campaign_id: "camp-1", time_zone: null, agreed_at: "2026-12-01T10:00:00Z", stopped_at: null, stopped_by: null });

for (const size of [{ width: 1280, height: 720 }, { width: 640, height: 400 }, { width: 320, height: 640 }]) {
  test(`finding a number keeps its box and its answer on the screen, at ${size.width}`, async ({ page, browserName }) => {
    await page.setViewportSize(size);
    // a slow machine draws what the search brought after the search is over, which is when the box was lost
    if (browserName === "chromium") await (await page.context().newCDPSession(page)).send("Emulation.setCPUThrottlingRate", { rate: 12 });
    // an extension or a screen reader reads each live region as it changes, which changes what is drawn first
    await page.addInitScript(() =>
      document.addEventListener("DOMContentLoaded", () =>
        new MutationObserver((changes) => {
          for (const change of changes) {
            const at = change.target instanceof Element ? change.target : change.target.parentElement;
            void at?.closest<HTMLElement>("[aria-live], [role=status], [role=alert]")?.innerText;
          }
        }).observe(document.body, { subtree: true, childList: true, characterData: true }),
      ),
    );
    const all = Array.from({ length: 28 }, (_, i) => text(i, `+1555000${String(i).padStart(4, "0")}`));
    const reply = { from_number: "+15550000001", to_number: "+15550000000", body: "Yes please", received_at: "2026-12-30T11:00:00Z" };
    const brand = { brand_id: "brand-1", type: "standard", status: "verified" };
    const campaign = { campaign_id: "camp-1", brand_id: "brand-1", use_case: "reminders", marketing: false, status: "approved" };
    await stub(page, (path, _method, url) => {
      if (path === "me") return { role: "admin" };
      if (path !== "sms") return undefined;
      const find = url.searchParams.get("find");
      return {
        can_send: true,
        brands: [brand],
        campaigns: [campaign],
        numbers: [{ number: "+15550000000", campaign_id: "camp-1" }],
        opt_ins: 1,
        opt_outs: 0,
        consents: find ? [consent("+15551230141")] : [consent("+15551230141"), consent("+15550000001"), consent("+15550000002")],
        messages: find ? [] : all,
        inbound: find ? [] : [reply, { ...reply, body: "Thanks" }],
      };
    });
    await page.goto("/texting");
    await signIn(page, "aah_browser_test_key");
    const box = page.getByRole("searchbox", { name: "Find a number" }).or(page.getByRole("textbox", { name: "Find a number" })).first();
    await box.focus();
    await box.fill("0141");
    await box.press("Enter");
    await expect(page.getByText("Numbers found: 1.").last()).toBeVisible();
    await expect(box).toBeFocused();
    await expect(box).toBeInViewport({ ratio: 1 });
    await expect(page.locator(".answered, .ok-note").filter({ hasText: "Numbers found: 1." }).first()).toBeInViewport();
  });
}

for (const size of [{ width: 1280, height: 720 }, { width: 320, height: 640 }]) {
  test(`the last of the older texts takes the focus where they appear, at ${size.width}`, async ({ page }) => {
    await page.setViewportSize(size);
    const all = Array.from({ length: 63 }, (_, i) => text(i, `+1555000${String(i).padStart(4, "0")}`));
    await stub(page, (path, _method, url) => {
      if (path === "me") return { role: "admin" };
      if (path !== "sms") return undefined;
      const older = url.searchParams.size > 0;
      return { can_send: true, brands: [], campaigns: [], numbers: [], opt_ins: 0, opt_outs: 0, consents: [], messages: older ? all : all.slice(0, 50), inbound: [], older_texts: !older };
    });
    await page.goto("/texting");
    await signIn(page, "aah_browser_test_key");
    const more = page.getByRole("button", { name: "Show older texts" });
    await more.press("Enter");
    const first = page.getByRole("list", { name: "Texts", exact: true }).getByRole("listitem").nth(50);
    await expect(first).toBeFocused();
    await expect(first).toBeInViewport();
    await expect(page.locator("#announcer")).toHaveText("13 older texts shown.");
  });
}

const key = (i: number) => ({ id: `id-${i}`, label: `Key ${i}`, role: "viewer", created_at: "2026-12-01T10:00:00Z", revoked_at: null, current: i === 0 });

for (const size of [{ width: 1280, height: 650 }, { width: 640, height: 400 }, { width: 320, height: 640 }]) {
  test(`a new key stays on the screen when the list it joins grows above it, at ${size.width}`, async ({ page }) => {
    await page.setViewportSize(size);
    let keys = [key(0), key(1), key(2), key(3)];
    let reads = 0;
    await stub(page, (path, method) => {
      if (path === "me") return { role: "admin" };
      if (path === "access/keys" && method === "POST") {
        keys = [...keys, { ...key(4), label: "Sam" }];
        return { key: "aah_shown_once_0000000000000000000000", label: "Sam", role: "viewer" };
      }
      if (path === "access") reads += 1;
      if (path === "access") return { portal_url: null, can_connect_store: false, can_add_client: false, keys, stores: [], connections: [] };
      if (path === "access/platforms") return { platforms: [] };
      return undefined;
    });
    // the list is read again after the key is shown, and a server takes a moment over it
    await page.route(`${API}/access`, async (route) => {
      if (reads > 0 && route.request().method() === "GET") await new Promise((done) => setTimeout(done, 600));
      await route.fallback();
    });
    await page.goto("/access");
    await signIn(page, "aah_browser_test_key");
    const name = page.getByLabel("Who the key is for");
    await name.fill("Sam");
    // Make key just high enough for the key to be drawn whole under it: nothing has to scroll until the list above grows
    const make = page.getByRole("button", { name: "Make key" });
    await make.evaluate((button: HTMLElement) => {
      button.focus({ preventScroll: true });
      window.scrollBy(0, button.getBoundingClientRect().bottom - (window.innerHeight - 130));
    });
    await page.keyboard.press("Enter");
    await expect.poll(() => reads).toBeGreaterThan(1);
    await page.waitForLoadState("networkidle");
    const copy = page.getByRole("button", { name: "Copy the new key" });
    await expect(copy).toBeFocused();
    await expect(copy).toBeInViewport({ ratio: 1 });
  });
}

async function openInventory(page: Page): Promise<void> {
  await planRunsAgain();
  await page.goto("/inventory");
  await signIn(page, KEY_A_OPERATOR);
  await expect(page.getByTestId("plan-date")).toBeVisible();
  // everything that is still arriving is in before anything is pressed: WebKit does not hold the page where it is when words arrive above
  await expect(page.getByRole("button", { name: "Read stock from the store" })).toBeVisible();
  await page.waitForLoadState("networkidle");
}

for (const size of [{ width: 1280, height: 720 }, { width: 640, height: 400 }]) {
  test(`saving a promotion leaves the page where it was, and Escape leaves the focus in sight, at ${size.width}`, async ({ page, browserName }) => {
    await page.setViewportSize(size);
    await openInventory(page);
    const form = page.locator("form", { has: page.getByRole("button", { name: "Save promotion" }) });
    // a month of its own for each size, and a year for each engine since all three share one database: a promotion entered twice is refused
    const year = { chromium: 2031, firefox: 2032, webkit: 2033 }[browserName];
    const month = size.width === 1280 ? "03" : "05";
    await form.getByLabel("From", { exact: true }).fill(`${year}-${month}-01`);
    await form.getByLabel("To", { exact: true }).fill(`${year}-${month}-03`);
    const save = page.getByRole("button", { name: "Save promotion" });
    await save.press("Enter");
    await expect(page.locator(".ok-note").filter({ hasText: "Promotion saved." })).toBeFocused();
    await expect(save).toBeInViewport();
    // into the notice by the keyboard: it is stuck to the top of the window, so the page has no reason to move
    const before = await page.evaluate(() => window.scrollY);
    await page.keyboard.press("Tab");
    await expect(page.getByRole("button", { name: "Undo" })).toBeFocused();
    await page.keyboard.press("Tab");
    await expect(page.getByRole("button", { name: "Dismiss" })).toBeFocused();
    expect(await page.evaluate(() => window.scrollY)).toBe(before);
    await page.keyboard.press("Escape");
    await expect.poll(() => page.evaluate(() => {
      const at = document.activeElement!.getBoundingClientRect();
      return at.bottom > 0 && at.top < window.innerHeight;
    })).toBe(true);
  });
}

test("Recalculate plan stays where it was when its answer is written above it, at 200% zoom", async ({ page }) => {
  await page.setViewportSize({ width: 640, height: 400 });
  await openInventory(page);
  const press = page.getByRole("button", { name: "Recalculate plan" });
  // what stands beside it does not stretch the button to its own height
  expect((await press.boundingBox())!.height).toBeLessThan(50);
  // near the bottom of a page not scrolled yet, where the browser has nothing to hold on to and the notice pushes the button off
  const below = await press.evaluate((button) => Math.ceil(button.getBoundingClientRect().bottom + window.scrollY));
  await page.setViewportSize({ width: 640, height: below + 8 });
  await press.evaluate((button: HTMLElement) => {
    window.scrollTo(0, 0);
    button.focus({ preventScroll: true });
  });
  await page.keyboard.press("Enter");
  // the browser test has no planning service, so the answer is the refusal: it is written in the same place as the notice
  await expect(page.getByRole("alert").filter({ hasText: "no plan to recalculate" })).toBeVisible();
  await expect(press).toBeFocused();
  await expect(press).toBeInViewport({ ratio: 1 });
});

test("an answer beside the stock button never lies over it, at 200% zoom", async ({ page }) => {
  await page.setViewportSize({ width: 640, height: 400 });
  const fail = (detail: string) => (route: Route) =>
    route.request().method() === "OPTIONS" ? route.fulfill({ status: 204, headers: CORS }) : route.fulfill({ status: 424, headers: CORS, contentType: "application/json", body: JSON.stringify({ detail }) });
  await page.route(`${API}/inventory/suppliers`, fail("The supplier list could not be read."));
  await page.route(`${API}/inventory/stock`, fail("The store could not be reached, so no stock was read. Check its address, then try again."));
  await openInventory(page);
  const read = page.getByRole("button", { name: "Read stock from the store" });
  await expect(page.getByRole("alert").filter({ hasText: "supplier list" })).toBeAttached();
  // the button low in the window, where a pinned answer wants the very place it stands
  await read.evaluate((button: HTMLElement) => {
    button.focus({ preventScroll: true });
    window.scrollBy(0, button.getBoundingClientRect().top - (window.innerHeight - 74));
  });
  const overlap = () =>
    read.evaluate((button) => Math.round(button.getBoundingClientRect().bottom - button.parentElement!.querySelector(":scope > .said")!.getBoundingClientRect().top));
  await expect.poll(overlap).toBeLessThanOrEqual(0);
  await page.keyboard.press("Enter");
  await expect(page.getByRole("alert").filter({ hasText: "no stock was read" })).toBeInViewport({ ratio: 1 });
  await expect(read).toBeInViewport({ ratio: 1 });
  await expect.poll(overlap).toBeLessThanOrEqual(0);
});

test("the answer to a saved supplier never lies over its button, on a phone", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 640 });
  // a supplier with one product, saved by a server that takes it
  const product = { id: "p1", product_title: "Canvas Tote", variant_title: "Default Title", sku: "TOTE", supplier: "Harbor Textiles", moq: 1, pack_size: 1, unit_cost_minor: null, currency: null };
  await page.route(`${API}/inventory/suppliers`, (route) =>
    route.request().method() === "OPTIONS"
      ? route.fulfill({ status: 204, headers: CORS })
      : route.fulfill({ status: 200, headers: CORS, contentType: "application/json", body: JSON.stringify({ suppliers: [{ name: "Harbor Textiles", lead_time_days: 14 }], products: [product], products_saved: 1 }) }),
  );
  await openInventory(page);
  await page.locator("summary", { hasText: "Suppliers and lead times" }).click();
  await page.getByRole("button", { name: /^Change / }).first().press("Enter");
  const save = page.getByRole("button", { name: "Save supplier" });
  // low in the window, where the pinned answer wants the very place it stands
  await save.evaluate((button: HTMLElement) => {
    button.focus({ preventScroll: true });
    window.scrollBy(0, button.getBoundingClientRect().top - (window.innerHeight - 90));
  });
  await page.keyboard.press("Enter");
  const answer = page.locator(".said", { has: page.locator(".ok-note, .error") }).filter({ visible: true }).first();
  await expect(answer).toBeVisible();
  const overlap = () =>
    save.evaluate((button) => {
      const here = button.getBoundingClientRect();
      return Math.max(
        0,
        ...[...document.querySelectorAll(".said")].map((said) => {
          const over = said.getBoundingClientRect();
          return over.height ? Math.round(Math.min(here.bottom, over.bottom) - Math.max(here.top, over.top)) : 0;
        }),
      );
    });
  await expect.poll(overlap).toBe(0);
  await expect(save).toBeInViewport({ ratio: 1 });
});

/** Access with one connected store, on a phone: a disconnect changes the list, and may change a draft order. */
const accessFacts = (stores: unknown[]) => ({
  portal_url: null,
  can_connect_store: true,
  can_add_client: false,
  keys: [{ id: "k1", label: "Owner", role: "admin", created_at: "2026-12-01T10:00:00Z", revoked_at: null, last_used_at: null, current: true }],
  stores,
  connections: [],
});
const SHOP = { id: "c1", shop: "demo-store.invalid", name: null };

async function askToDisconnect(page: Page): Promise<void> {
  await page.goto("/access");
  await signIn(page, "aah_browser_test_key");
  await page.getByLabel("Disconnect demo-store.invalid", { exact: true }).focus();
  await page.keyboard.press("Enter");
  await page.getByRole("button", { name: "Yes, disconnect it: demo-store.invalid" }).focus();
}

for (const size of [{ width: 390, height: 844 }, { width: 1366, height: 800 }]) {
  test(`what a disconnect did is on the screen, with the keyboard on it, at ${size.width}`, async ({ page }) => {
    await page.setViewportSize(size);
    let gone = false;
    await stub(page, (path, method) => {
      if (path === "me") return { role: "admin" };
      if (path === "access") return accessFacts(gone ? [] : [SHOP]);
      if (path === "platforms") return { platforms: [] };
      if (method === "POST" && path === "access/connections/c1/disconnect") {
        gone = true;
        return { figures_kept: true, draft_lines_removed: 1 };
      }
      return undefined;
    });
    await askToDisconnect(page);
    await page.keyboard.press("Enter");
    const said = page.locator(".ok-note").filter({ hasText: "Its products were taken off your draft orders (lines: 1)." });
    await expect(said).toBeInViewport({ ratio: 1 });
    await expect(said).toBeFocused();
  });
}

test("a disconnect that gets no answer says so on a phone's screen", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await stub(page, (path) => (path === "me" ? { role: "admin" } : path === "access" ? accessFacts([SHOP]) : path === "platforms" ? { platforms: [] } : undefined));
  await page.route(`${API}/access/connections/**`, (route) => (route.request().method() === "OPTIONS" ? route.fulfill({ status: 204, headers: CORS }) : route.abort()));
  await askToDisconnect(page);
  await page.keyboard.press("Enter");
  await expect(page.getByRole("alert").filter({ hasText: "Check in the list whether the store is still connected." })).toBeInViewport({ ratio: 1 });
});

for (const pressed of ["Find", "Show older texts"]) {
  test(`"${pressed}" that fails on Texting says so on a phone's screen`, async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    const all = Array.from({ length: 50 }, (_, i) => text(i, `+1555000${String(i).padStart(4, "0")}`));
    let down = false;
    await stub(page, (path) => {
      if (path === "me") return { role: "admin" };
      if (path !== "sms") return undefined;
      return { can_send: true, brands: [], campaigns: [], numbers: [], opt_ins: 1, opt_outs: 0, consents: [consent("+15551230141")], messages: all, inbound: [], older_texts: true };
    });
    await page.route(`${API}/sms**`, (route) => (down && route.request().method() !== "OPTIONS" ? route.abort() : route.fallback()));
    await page.goto("/texting");
    await signIn(page, "aah_browser_test_key");
    const button = page.getByRole("button", { name: pressed, exact: true });
    await button.focus();
    await button.evaluate((b) => b.scrollIntoView({ block: "center" }));
    down = true;
    await page.keyboard.press("Enter");
    await expect(page.getByRole("alert").filter({ hasText: "Could not reach the server." })).toBeInViewport({ ratio: 1 });
    await expect(button).toBeInViewport();
  });
}


test(`"Show older posts" that fails says so on a phone's screen`, async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const posts = Array.from({ length: 30 }, (_, i) => ({ id: `p${i}`, network: "bluesky", account: "a.invalid", text: `Post ${i}`, title: "", link: "", image_url: "", state: "published", detail: "", publish_at: "2026-12-30T10:00:00Z", published_at: "2026-12-30T10:00:00Z", remote_id: "" }));
  let down = false;
  await stub(page, (path) => (path === "me" ? { role: "admin" } : path === "social" ? { accounts: [], posts, older: true } : undefined));
  await page.route(`${API}/social**`, (route) => (down && route.request().method() !== "OPTIONS" ? route.abort() : route.fallback()));
  await page.goto("/publish");
  await signIn(page, "aah_browser_test_key");
  const button = page.getByRole("button", { name: "Show older posts", exact: true });
  await button.focus();
  await button.evaluate((b) => b.scrollIntoView({ block: "center" }));
  down = true;
  await page.keyboard.press("Enter");
  await expect(page.getByRole("alert").filter({ hasText: "Could not reach the server." })).toBeInViewport({ ratio: 1 });
  await expect(button).toBeInViewport();
});

// a press far down the dashboard whose failure is said at the top of it
for (const pressed of ["Show 90 days", "Try again to load the sync log"]) {
  test(`"${pressed}" that fails says so on a short phone's screen`, async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 640 });
    const figures = { window_days: 7, metrics: ["gross_sales", "orders"], points: [], last_synced_at: null, today: "2027-01-01", earlier_points: [], history_from: null, store_from: null, store_from_names: [], read_to: null, read_to_names: [], late: [], disconnected: [], unread_stores: [], catalog: {} };
    const connection = { id: "c1", platform: "shopify", external_account: "demo-store.invalid", display_name: null, status: "active" };
    let down = false;
    await stub(page, (path) => {
      if (path === "me") return { role: "admin" };
      if (path === "connections") return { connections: [connection] };
      if (path === "kpis") return figures;
      // unread for one of the two, which is what offers to read the sync log again
      if (path === "runs" && pressed === "Show 90 days") return { runs: [] };
      return undefined;
    });
    await page.route(`${API}/**`, (route) => (down && route.request().method() !== "OPTIONS" ? route.abort() : route.fallback()));
    await page.goto("/");
    await signIn(page, "aah_browser_test_key");
    const button = page.getByRole("button", { name: pressed, exact: true });
    await button.focus();
    await button.evaluate((b) => b.scrollIntoView({ block: "center" }));
    down = true;
    await page.keyboard.press("Enter");
    await expect(page.getByRole("alert").filter({ hasText: "Could not reach the server." })).toBeInViewport({ ratio: 1 });
  });
}
