// OBSERVE-OK: a Playwright test; every action is followed by an assertion on what the page shows.
/**
 * What only a real layout can show: that a control reached by the keyboard, the sentence beside it and the answer to a press are whole and on
 * the screen. jsdom has no sizes, so these are not in the Vitest suite.
 */
import { expect, test, type Locator, type Page, type Route } from "@playwright/test";
import { KEY_A_OPERATOR } from "../tests/fixtures";
import { planRunsAgain } from "./plan";

const API = "http://127.0.0.1:8000/api";
const CORS = { "access-control-allow-origin": "*", "access-control-allow-headers": "*", "access-control-allow-methods": "GET,POST,OPTIONS" };

async function stub(page: Page, answer: (path: string, method: string) => unknown): Promise<void> {
  await page.route(`${API}/**`, async (route: Route) => {
    const method = route.request().method();
    if (method === "OPTIONS") return route.fulfill({ status: 204, headers: CORS });
    const path = new URL(route.request().url()).pathname.slice("/api/".length);
    const body = answer(path, method);
    await route.fulfill({ status: body === undefined ? 404 : 200, headers: CORS, contentType: "application/json", body: JSON.stringify(body ?? { detail: "not found" }) });
  });
}

async function signIn(page: Page, key: string): Promise<void> {
  await page.getByLabel("API key").fill(key);
  await page.getByLabel("API key").press("Enter");
}

/** How far `inner` sticks out of `outer` to either side, in pixels. */
async function outside(inner: Locator, outer: Locator): Promise<number> {
  const [a, b] = [await inner.boundingBox(), await outer.boundingBox()];
  if (!a || !b) return Number.POSITIVE_INFINITY;
  return Math.max(0, b.x - a.x, a.x + a.width - (b.x + b.width));
}

const SHIPMENT = { order_id: "1003", tracking_number: "1Z999AA10123456784", status: "tracking", tracking_status: "InTransit", note: null, task_status: null, task_id: null, customer_told: true, needs: null };

for (const size of [{ width: 1280, height: 800 }, { width: 320, height: 640 }]) {
  test(`what removing a shipment does is read whole beside its button, at ${size.width}`, async ({ page }) => {
    await page.setViewportSize(size);
    await stub(page, (path) => (path === "me" ? { role: "admin" } : path === "shipments" ? { shipments: [SHIPMENT] } : undefined));
    await page.goto("/operations");
    await signIn(page, "aah_browser_test_key");
    const summary = page.locator('summary[aria-label="Remove order 1003"]');
    await summary.focus();
    await page.keyboard.press("Enter");
    await page.keyboard.press("Tab");
    const yes = page.getByRole("button", { name: "Yes, remove it: order 1003" });
    await expect(yes).toBeFocused();
    const wrap = page.getByRole("region", { name: "Followed orders, scrollable" });
    await expect.poll(() => outside(yes, wrap)).toBeLessThanOrEqual(1);
    await expect.poll(() => outside(page.getByText("It is taken off this list and no longer followed."), wrap)).toBeLessThanOrEqual(1);
  });
}

/** How much of the focused control is not to be seen: past an edge of its table, or under the column pinned at the left. */
const hidden = (page: Page) =>
  page.evaluate(() => {
    const el = document.activeElement as HTMLElement;
    const wrap = el.closest(".table-wrap") as HTMLElement;
    const at = el.getBoundingClientRect();
    const box = wrap.getBoundingClientRect();
    const pinned = el.closest("tr")?.firstElementChild;
    const covers = pinned && !pinned.contains(el) && getComputedStyle(pinned).position === "sticky";
    const left = covers ? pinned.getBoundingClientRect().right : box.left;
    return Math.max(0, left - at.left, at.right - box.right);
  });

test("a column's sort button reached by Tab is whole, at 200% zoom and narrower", async ({ page }) => {
  await planRunsAgain();
  await page.setViewportSize({ width: 640, height: 400 });
  await page.goto("/inventory");
  await signIn(page, KEY_A_OPERATOR);
  // the planning table is the one with buttons in its head
  const sorts = page.locator(".table-wrap.inv-wide", { has: page.locator("thead button") }).first().locator("thead button");
  await expect(sorts.first()).toBeVisible();
  const count = await sorts.count();
  expect(count).toBeGreaterThan(3);
  for (const width of [640, 520, 420]) {
    await page.setViewportSize({ width, height: 400 });
    await sorts.first().focus();
    for (const step of ["Tab", "Shift+Tab"]) {
      for (let i = 1; i < count; i += 1) {
        await page.keyboard.press(step);
        await expect.poll(() => hidden(page), { message: `button ${i} after ${step} at ${width}`, timeout: 3000 }).toBeLessThanOrEqual(1);
      }
    }
  }
});

test("the answer to a press at the foot of the window is brought into view, with the box still on screen", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const overview = {
    can_send: true, brands: [{ brand_id: "acme", type: "low_volume_standard", status: "verified", tax_id: "12-345" }],
    campaigns: [{ campaign_id: "visits", brand_id: "acme", use_case: "reminders", marketing: false, status: "approved", opt_out_reply: "stop", help_reply: "help" }],
    numbers: [], opt_ins: 0, opt_outs: 0, consents: [], messages: [], inbound: [], older_texts: false, older_replies: false,
  };
  await stub(page, (path, method) => {
    if (path === "me") return { role: "admin" };
    if (path === "sms") return overview;
    if (path === "sms/numbers" && method === "POST") return { number: "+15550100009" };
    return undefined;
  });
  await page.goto("/texting");
  await signIn(page, "aah_browser_test_key");
  const box = page.getByLabel("Sending number");
  await box.fill("+15550100009");
  // the box sits at the very bottom of the window, where Tab leaves it
  await box.evaluate((el) => window.scrollBy(0, el.getBoundingClientRect().bottom - window.innerHeight));
  await box.press("Enter");
  const answer = page.locator(".ok-note").filter({ hasText: "+15550100009" });
  await expect(answer).toBeInViewport({ ratio: 1 });
  await expect(box).toBeInViewport({ ratio: 1 });
});

test("the sentence of an open two press box wraps in any table cell, head or body", async ({ page }) => {
  await page.goto("/");
  await page.getByLabel("API key").waitFor();
  const wraps = await page.evaluate(() => {
    const box = '<details class="ask" open><summary>Remove</summary><p>It is taken off this list and no longer followed.</p></details>';
    document.body.insertAdjacentHTML("beforeend", `<div class="table-wrap"><table><thead><tr><th>${box}</th></tr></thead><tbody><tr><th>${box}</th><td>${box}</td></tr></tbody></table></div>`);
    return [...document.querySelectorAll("details.ask p")].map((p) => getComputedStyle(p).whiteSpace);
  });
  expect(wraps).toEqual(["normal", "normal", "normal"]);
});
