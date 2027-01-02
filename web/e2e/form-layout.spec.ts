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
    numbers: [], opt_ins: 0, opt_outs: 0, consents: [], messages: [],
    inbound: [{ from_number: "+15550000001", to_number: "+15550000002", body: "Thanks", received_at: "2026-12-30T10:00:00Z" }],
  },
  access: { keys: [], stores: [], clients: [], connections: [], disconnected: [], portal_url: null, can_connect_store: true, can_add_client: false },
  platforms: {
    platforms: [
      {
        platform: "amazon",
        label: "Amazon Selling Partner API",
        metrics: [],
        fields: [
          { key: "refresh_token", label: "Refresh token", secret: true },
          { key: "client_id", label: "LWA client id", secret: false },
          { key: "client_secret", label: "LWA client secret", secret: true },
          { key: "marketplace_ids", label: "Marketplace ids", secret: false },
        ],
      },
    ],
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

  test(`the character count has its place before anything is typed, so no box moves, at ${width}`, async ({ page }) => {
    await open(page, "/publish", width);
    const form = page.getByRole("form", { name: "Write a post" });
    const title = form.getByLabel("Title (Pinterest) or image description");
    await expect(title).toBeVisible();
    // where it stands on the page, not in the window: typing may scroll the window
    const place = () => title.evaluate((el) => { const r = el.getBoundingClientRect(); return { x: r.left + window.scrollX, y: r.top + window.scrollY }; });
    const before = await place();
    await form.getByRole("textbox", { name: "Text", exact: true }).fill("H");
    await expect(form.getByText("1 of 300 characters for Bluesky")).toBeVisible();
    expect(await place()).toEqual(before);
  });

  test(`after a refusal to connect, the boxes still stand in the order Tab takes them, at ${width}`, async ({ page }) => {
    await open(page, "/access", width);
    await page.getByRole("combobox", { name: "Platform", exact: true }).selectOption("amazon");
    await page.getByRole("button", { name: "Connect account" }).click();
    await expect(page.getByRole("alert").filter({ hasText: "Give Refresh token" })).toBeVisible();
    const boxes = await page.locator('input[name^="field-"]').evaluateAll((all) =>
      all.map((el) => ({ top: el.getBoundingClientRect().top, left: el.getBoundingClientRect().left })),
    );
    expect(boxes).toHaveLength(4);
    for (let i = 1; i < boxes.length; i++) {
      const [was, now] = [boxes[i - 1], boxes[i]];
      expect(now.top > was.top + 4 || (Math.abs(now.top - was.top) <= 4 && now.left > was.left), JSON.stringify(boxes)).toBe(true);
    }
  });
}

test("the AI summary switch keeps its knob inside the track, at the left when off and the right when on", async ({ page }) => {
  await page.goto("/reports");
  await page.getByLabel("API key").fill(KEY_A_OPERATOR);
  await page.getByLabel("API key").press("Enter");
  const track = page.getByRole("switch");
  for (const on of [false, true]) {
    await expect(track).toHaveAttribute("aria-checked", String(on));
    // the knob slides, so the gap to its end is read until it has arrived
    await expect
      .poll(async () => {
        const outer = (await track.boundingBox())!;
        const knob = (await track.locator("span").boundingBox())!;
        const gap = on ? outer.x + outer.width - (knob.x + knob.width) : knob.x - outer.x;
        return gap >= 0 && gap <= 2;
      })
      .toBe(true);
    await track.click();
  }
});

test("no subheading is drawn as large as the section heading above it", async ({ page }) => {
  await open(page, "/texting", 1280);
  await expect(page.getByRole("heading", { name: "Replies received" })).toBeVisible();
  const size = (all: Element[]) => all.map((el) => parseFloat(getComputedStyle(el).fontSize));
  const sections = await page.locator("main h2").evaluateAll(size);
  const subs = await page.locator("main h3").evaluateAll(size);
  expect(Math.max(...subs)).toBeLessThan(Math.min(...sections));
});
