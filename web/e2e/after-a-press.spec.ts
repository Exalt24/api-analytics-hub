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
}

for (const size of [{ width: 1280, height: 720 }, { width: 640, height: 400 }]) {
  test(`saving a promotion leaves the page where it was, and Escape leaves the focus in sight, at ${size.width}`, async ({ page }) => {
    await page.setViewportSize(size);
    await openInventory(page);
    const form = page.locator("form", { has: page.getByRole("button", { name: "Save promotion" }) });
    // a month of its own for each size: a promotion entered twice is refused
    const month = size.width === 1280 ? "03" : "05";
    await form.getByLabel("From", { exact: true }).fill(`2031-${month}-01`);
    await form.getByLabel("To", { exact: true }).fill(`2031-${month}-03`);
    const save = page.getByRole("button", { name: "Save promotion" });
    await save.press("Enter");
    await expect(page.locator(".ok-note").filter({ hasText: "Promotion saved." })).toBeFocused();
    await expect(save).toBeInViewport();
    await page.keyboard.press("Escape");
    await expect.poll(() => page.evaluate(() => {
      const at = document.activeElement!.getBoundingClientRect();
      return at.bottom > 0 && at.top < window.innerHeight;
    })).toBe(true);
  });
}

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
