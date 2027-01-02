// OBSERVE-OK: a Playwright test; every action is followed by an assertion on what the page shows, and each test ends with a screenshot.
/**
 * What a keyboard, a thumb and a contrast theme need, on the built app: a focused button that is not under the pinned column, choices that can still be told apart
 * when the page's colours are taken away, presses at least 24 pixels high, and long names that do not push a phone sideways. The agency's API is a stand-in.
 */
import { expect, test, type Page } from "@playwright/test";
import { KEY_A, KEY_A_OPERATOR } from "../tests/fixtures";

const API = "http://127.0.0.1:8000/api";
const CORS = { "access-control-allow-origin": "*", "access-control-allow-headers": "*", "access-control-allow-methods": "GET,POST,OPTIONS" };
const PHONE = { width: 390, height: 700 };

const days = Array.from({ length: 7 }, (_, i) => `2026-11-0${i + 1}`);
const request = { document_name: "kb agreement.txt", signer_name: "Ana Reyes", signer_email: "ana@example.com", created_at: "2026-12-30T01:00:00Z", expires_at: "2027-01-02T01:00:00Z" };
const LONG_NAME = "kb_accounts_department_of_the_finance_team_at_demo_agency_client";
const ANSWERS: Record<string, unknown> = {
  "access/keys": { key: "aah_kb_shown_once_key", label: LONG_NAME, role: "viewer" },
  me: { role: "admin", account: "Alpha Outfitters", slug: "alpha" },
  connections: { connections: [] },
  runs: { runs: [] },
  kpis: { window_days: 7, metrics: [], today: "2026-11-07", last_synced_at: null, points: days.flatMap((observed_on) => [{ observed_on, metric_key: "orders", value_numeric: 1234, currency: null }, { observed_on, metric_key: "gross_sales", value_numeric: 98_765_400, currency: "USD" }, { observed_on, metric_key: "net_sales", value_numeric: 87_654_300, currency: "USD" }]) },
  "esign/requests": { requests: [{ ...request, id: "r1", status: "pending", client_link: "https://alpha.portal.example/sign/r1" }, { ...request, id: "r2", status: "signed", client_link: null }] },
  access: { portal_url: "https://alpha.portal.example/", can_connect_store: true, can_add_client: true, keys: [{ id: "k1", label: "owner", role: "admin", created_at: "2026-12-01T00:00:00Z", revoked_at: null, current: true }, { id: "k2", label: "Ana", role: "viewer", created_at: "2026-12-02T00:00:00Z", revoked_at: null, current: false }] },
};

async function open(page: Page, path: string, as: string = KEY_A): Promise<void> {
  await page.route(`${API}/**`, async (route) => {
    if (route.request().method() === "OPTIONS") return route.fulfill({ status: 204, headers: CORS });
    const name = new URL(route.request().url()).pathname.slice("/api/".length);
    const body = ANSWERS[name];
    await route.fulfill({ status: body ? 200 : 404, headers: CORS, contentType: "application/json", body: JSON.stringify(body ?? { detail: "not found" }) });
  });
  await page.addInitScript((key) => window.localStorage.setItem("apiKey", key), as);
  await page.goto(path);
}

const sideways = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
const styleOf = (page: Page, selector: string, property: string) => page.locator(selector).first().evaluate((el, name) => getComputedStyle(el).getPropertyValue(name), property);

test.describe("within reach", () => {
  test.afterEach(async ({ page }, testInfo) => {
    await page.screenshot({ path: testInfo.outputPath("final.png"), fullPage: true });
  });

  test("a column button reached by the keyboard on a phone is not under the day column", async ({ page }) => {
    await page.setViewportSize(PHONE);
    await open(page, "/");
    const table = page.getByRole("region", { name: "Daily figures, scrollable" });
    await table.getByRole("button", { name: "Day", exact: true }).focus();
    const pinned = table.locator("thead th").first();
    for (let press = 0; press < 5; press += 1) {
      await page.keyboard.press("Tab");
      const column = (await pinned.boundingBox())!;
      const focused = (await page.locator(":focus").boundingBox())!;
      expect(focused.x, `after ${press + 1} presses of Tab`).toBeGreaterThanOrEqual(column.x + column.width - 1);
    }
  });

  test("a contrast theme still shows the chosen range, a button and which way a switch is", async ({ page }) => {
    await page.emulateMedia({ forcedColors: "active" });
    await open(page, "/");
    await expect(page.getByRole("button", { name: "7 days" })).toBeVisible();
    expect(await styleOf(page, '.seg[aria-pressed="true"]', "background-color")).not.toBe(await styleOf(page, '.seg[aria-pressed="false"]', "background-color"));
    expect(await styleOf(page, "button.primary", "border-top-width")).toBe("1px");
    await page.getByRole("link", { name: "Reports" }).click();
    const toggle = page.getByRole("switch");
    await expect(toggle).toBeVisible();
    const look = async () => ({ track: await styleOf(page, '[data-slot="switch"]', "background-color"), thumb: await styleOf(page, '[data-slot="switch-thumb"]', "background-color") });
    const off = await look();
    await toggle.press("Space");
    await expect(toggle).toBeChecked();
    await page.mouse.move(0, 0);
    await expect.poll(async () => (await look()).track).not.toBe(off.track);
    const on = await look();
    expect(off.thumb).not.toBe(off.track);
    expect(on.thumb).not.toBe(on.track);
  });

  for (const path of ["/", "/signing", "/access", "/inventory", "/reports"]) {
    test(`every press on ${path} is at least 24 pixels high on a phone`, async ({ page }) => {
      await page.setViewportSize(PHONE);
      await open(page, path);
      await expect(page.getByText("Signed in with an API key.")).toBeVisible();
      for (const summary of await page.locator("details.ask > summary").all()) await summary.click();
      const low = await page.locator("main button:visible, main summary:visible").evaluateAll((all) =>
        all.filter((el) => el.getAttribute("role") !== "switch" && el.getBoundingClientRect().height < 23.5).map((el) => `${el.textContent} ${el.getBoundingClientRect().height}`),
      );
      expect(low).toEqual([]);
      expect(await sideways(page)).toBeLessThanOrEqual(0);
    });
  }

  test("a figure in the millions stays on a phone's screen, in a wide font too", async ({ page }) => {
    await page.setViewportSize(PHONE);
    await open(page, "/");
    await expect(page.getByText("$6,913,578.00")).toBeVisible();
    // the widest faces a phone is likely to draw figures in
    await page.addStyleTag({ content: '* { font-family: Verdana, "DejaVu Sans", sans-serif !important }' });
    expect(await sideways(page)).toBeLessThanOrEqual(0);
  });

  test("a new key with a long name is on a phone's screen, with the focus on its Copy button", async ({ page }) => {
    await page.setViewportSize(PHONE);
    await open(page, "/access");
    await page.getByLabel("Who the key is for").fill(LONG_NAME);
    await page.getByLabel("Who the key is for").press("Enter");
    const copy = page.getByRole("button", { name: /copy the new key/i });
    await expect(copy).toBeFocused();
    await expect(copy).toBeInViewport();
    expect(await sideways(page)).toBeLessThanOrEqual(0);
  });

  test("a preset with a long name keeps Delete on a phone's screen", async ({ page }) => {
    const name = "kb monthly client summary for finance";
    await page.setViewportSize(PHONE);
    await open(page, "/reports", KEY_A_OPERATOR);
    await page.getByLabel("Preset name").fill(name);
    await page.getByRole("button", { name: "Save preset" }).click();
    const remove = page.getByRole("button", { name: `Delete ${name}` });
    await expect(remove).toBeVisible();
    for (const width of [390, 320]) {
      await page.setViewportSize({ width, height: 700 });
      const box = (await remove.boundingBox())!;
      expect(box.x + box.width, `${width} wide`).toBeLessThanOrEqual(width);
      expect(await sideways(page), `${width} wide`).toBeLessThanOrEqual(0);
    }
    await remove.click();
  });
});
