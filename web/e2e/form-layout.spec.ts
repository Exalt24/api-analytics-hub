// OBSERVE-OK: a Playwright test; every action is followed by an assertion on what the page shows.
/**
 * How wide a writing box is drawn, whether stored words fit in it and whether two cards stand apart. jsdom has no sizes, so these are not in
 * the Vitest suite.
 */
import { expect, test, type Locator, type Page, type Route } from "@playwright/test";
import { KEY_A_OPERATOR } from "../tests/fixtures";

const API = "http://127.0.0.1:8000/api";
const CORS = { "access-control-allow-origin": "*", "access-control-allow-headers": "*", "access-control-allow-methods": "GET,POST,OPTIONS" };

const LONG = "You will get no more texts from Alpha Outfitters. Reply START to hear from us again, or ring the shop on +1 555 000 0100 between nine and five on a working day if this was a mistake. Nothing else is sent.";
const WORDS = Array.from({ length: 14 }, (_, i) => `complaint ${i + 1}`);

const ANSWERS: Record<string, unknown> = {
  me: { role: "admin" },
  comments: {
    rules: { reply_rules: [], hide_keywords: WORDS, review_keywords: WORDS, hide_links: true },
    auto: false,
    queue: [{ comment_id: "p_1", message: "Where is my order?", reason: "asks a question", suggested: "reply", suggested_reply: "We have sent you a message.", created_at: "2026-12-30T10:00:00Z" }],
    done: [],
  },
  social: {
    can_connect: true,
    networks: { bluesky: [] },
    accounts: [{ id: "a1", network: "bluesky", account: "alpha.bsky.social", connected: true }],
    posts: [{ id: "p1", account_id: "a1", text: "Open late on Friday.", title: "", image_url: "", link: "", publish_at: "2027-03-01T10:00:00Z", state: "queued", result: "", detail: "", network: "bluesky", account: "alpha.bsky.social" }],
  },
  sms: {
    can_send: true,
    brands: [{ brand_id: "acme", type: "low_volume_standard", status: "verified", tax_id: "12-345" }],
    campaigns: [{ campaign_id: "visits", brand_id: "acme", use_case: "reminders", marketing: false, status: "approved", opt_out_reply: LONG, help_reply: LONG }],
    numbers: [], opt_ins: 0, opt_outs: 0, consents: [], messages: [], inbound: [],
  },
};

async function open(page: Page, path: string, width: number): Promise<void> {
  await page.setViewportSize({ width, height: 800 });
  await page.route(`${API}/**`, async (route: Route) => {
    if (route.request().method() === "OPTIONS") return route.fulfill({ status: 204, headers: CORS });
    const body = ANSWERS[new URL(route.request().url()).pathname.slice("/api/".length)];
    await route.fulfill({ status: body === undefined ? 404 : 200, headers: CORS, contentType: "application/json", body: JSON.stringify(body ?? { detail: "not found" }) });
  });
  await page.goto(path);
  await page.getByLabel("API key").fill("aah_browser_test_key");
  await page.getByLabel("API key").press("Enter");
}

/** A writing box is the reading width of the desktop page, or the whole of a narrow one. */
async function wide(box: Locator, width: number): Promise<void> {
  await expect(box).toBeVisible();
  const at = (await box.boundingBox())!;
  expect(at.width).toBeGreaterThanOrEqual(width > 600 ? 500 : width - 100);
  expect(at.x + at.width).toBeLessThanOrEqual(width);
}

/** Every word a box holds is on the screen without scrolling inside it. */
async function whole(box: Locator): Promise<void> {
  await expect(box).toBeVisible();
  const over = await box.evaluate((el) => ({ across: el.scrollWidth - el.clientWidth, down: el.scrollHeight - el.clientHeight }));
  expect(over.across, "cut off at the side").toBeLessThanOrEqual(1);
  expect(over.down, "cut off below").toBeLessThanOrEqual(1);
}

for (const width of [1280, 320]) {
  test(`the comment reply box and the rules boxes are wide and whole, at ${width}`, async ({ page }) => {
    await open(page, "/operations", width);
    await page.locator("summary", { hasText: "Reply" }).first().click();
    await wide(page.getByLabel("Your reply, shown publicly"), width);
    await page.locator("summary", { hasText: /^Rules$/ }).click();
    await wide(page.getByLabel(/^Reply rules/), width);
    for (const name of ["Hide when a comment says", "Always leave to a person when it says"]) await whole(page.getByLabel(name));
  });

  test(`the box a post is written in is wide, new and changed, at ${width}`, async ({ page }) => {
    await open(page, "/publish", width);
    await wide(page.getByRole("form", { name: /post/i }).first().getByRole("textbox", { name: "Text", exact: true }), width);
    await page.locator("summary", { hasText: /^Edit$/ }).first().click();
    await expect(page.getByRole("textbox", { name: "Text", exact: true })).toHaveCount(2);
    for (const box of await page.getByRole("textbox", { name: "Text", exact: true }).all()) await wide(box, width);
  });

  test(`a stored answer to STOP or HELP is shown whole, at ${width}`, async ({ page }) => {
    await open(page, "/texting", width);
    await page.locator("summary", { hasText: "Edit" }).last().click();
    const form = page.getByRole("form", { name: "Edit campaign visits" });
    for (const name of ["Answer to STOP", "Answer to HELP"]) {
      await expect(form.getByLabel(name)).toHaveValue(LONG);
      await whole(form.getByLabel(name));
    }
  });

  test(`the export card and the presets card stand apart and their buttons have no stray border, at ${width}`, async ({ page }) => {
    await page.setViewportSize({ width, height: 800 });
    await page.goto("/reports");
    await page.getByLabel("API key").fill(KEY_A_OPERATOR);
    await page.getByLabel("API key").press("Enter");
    const cards = page.locator('[data-slot="card"]');
    await expect(cards).toHaveCount(2);
    const [first, second] = [(await cards.nth(0).boundingBox())!, (await cards.nth(1).boundingBox())!];
    expect(second.y - (first.y + first.height)).toBeGreaterThanOrEqual(12);
    for (const name of ["Export report", "Save preset"]) {
      const border = await page.getByRole("button", { name }).evaluate((el) => {
        const style = getComputedStyle(el);
        return style.borderTopStyle === "none" ? 0 : parseFloat(style.borderTopWidth);
      });
      expect(border, name).toBe(0);
    }
  });
}
