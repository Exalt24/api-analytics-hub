// OBSERVE-OK: a Playwright test; every action is followed by an assertion on what the page shows.
/**
 * Two faults that have come back more than once, checked together on every page, the client portal included:
 *
 *   1. a pressed control that disables or removes itself leaves the keyboard on the body, so the next Tab starts again from the top;
 *   2. a live region that is created together with its words is often never read out.
 *
 * `kept` runs after every press here: the focus is on something, and no live region has appeared that was born with text (role="alert" is read on arrival and is left out).
 * A new control of either kind belongs in this file.
 */
import { expect, test, type Page, type Route } from "@playwright/test";
import { KEY_A, KEY_A_OPERATOR, KEY_B } from "../tests/fixtures";
import { planRunsAgain } from "./plan";
import { keepPortalCookies } from "./webkit-cookies";

const API = "http://127.0.0.1:8000/api";
const PORTAL = "http://alpha.localhost:3101";
const CORS = { "access-control-allow-origin": "*", "access-control-allow-headers": "*", "access-control-allow-methods": "GET,POST,OPTIONS" };
const PENDING = "11111111-1111-4111-8111-111111111111";

/** Note every live region that arrives on a page already holding words. */
async function watchRegions(page: Page): Promise<void> {
  await page.addInitScript(() => {
    const born: string[] = [];
    (window as unknown as { bornWithWords: string[] }).bornWithWords = born;
    const LIVE = '[role="status"], [aria-live]:not([aria-live="off"])';
    const start = () =>
      new MutationObserver((records) => {
        for (const record of records) {
          for (const node of record.addedNodes) {
            if (!(node instanceof HTMLElement)) continue;
            for (const region of [...(node.matches(LIVE) ? [node] : []), ...node.querySelectorAll<HTMLElement>(LIVE)]) {
              const words = region.textContent?.trim();
              if (words && region.getAttribute("role") !== "alert" && !region.id.startsWith("__next")) born.push(words);
            }
          }
        }
      }).observe(document.body, { childList: true, subtree: true });
    document.addEventListener("DOMContentLoaded", start);
  });
}

async function kept(page: Page, after: string): Promise<void> {
  await expect.poll(() => page.evaluate(() => document.activeElement !== null && document.activeElement !== document.body), { message: `focus after ${after}`, timeout: 5_000 }).toBe(true);
  expect(await page.evaluate(() => (window as unknown as { bornWithWords: string[] }).bornWithWords), `live regions born with words, after ${after}`).toEqual([]);
}

const said = (page: Page, words: string | RegExp) => expect(page.locator("#announcer")).toContainText(words);

async function stub(page: Page, answer: (path: string) => { status?: number; body: unknown } | undefined): Promise<void> {
  await page.route(`${API}/**`, async (route: Route) => {
    if (route.request().method() === "OPTIONS") return route.fulfill({ status: 204, headers: CORS });
    const path = new URL(route.request().url()).pathname.slice("/api/".length);
    const reply = answer(path) ?? { status: 404, body: { detail: "not found" } };
    await route.fulfill({ status: reply.status ?? 200, headers: CORS, contentType: "application/json", body: JSON.stringify(reply.body) });
  });
}

const EMPTY: Record<string, unknown> = { kpis: { window_days: 7, metrics: [], points: [], last_synced_at: null }, connections: { connections: [] }, runs: { runs: [] }, me: { role: "admin" } };

async function signIn(page: Page, key: string): Promise<void> {
  await page.getByLabel("API key").fill(key);
  await page.getByLabel("API key").press("Enter");
}

const press = async (page: Page, name: string | RegExp) => page.getByRole("button", { name }).first().press("Enter");

test.describe("no press drops the keyboard, and nothing is said by a region born with its words", () => {
  test.beforeEach(async ({ page }) => watchRegions(page));

  test("the dashboard: the key, Try again, Show 90 days and Sign out", async ({ page }) => {
    let broken = true;
    await stub(page, (path) => (path === "kpis" && broken ? { status: 503, body: { detail: "OperationalError" } } : EMPTY[path] ? { body: EMPTY[path] } : undefined));
    await page.goto("/");
    await signIn(page, "aah_browser_test_key");
    await kept(page, "Use key");
    broken = false;
    await press(page, "Try again");
    await kept(page, "Try again");
    await press(page, "Show 90 days");
    await kept(page, "Show 90 days");
    await press(page, "Sign out");
    await kept(page, "Sign out");
  });

  test("the dashboard: a refused key is said", async ({ page }) => {
    await stub(page, () => ({ status: 401, body: { detail: "invalid credentials" } }));
    await page.goto("/");
    await signIn(page, "aah_browser_test_key");
    await said(page, "The saved API key was not accepted.");
    await kept(page, "a refused key");
  });

  test("Inventory: Show everything, a promotion saved, undone and removed, a file and Stop", async ({ page }) => {
    await planRunsAgain();
    await page.goto("/inventory");
    await signIn(page, KEY_A_OPERATOR);
    await kept(page, "Use key");
    await page.getByLabel("Find").fill("zzzz");
    await press(page, "Show everything");
    await kept(page, "Show everything");

    await page.getByLabel("From", { exact: true }).fill("2027-02-10");
    await page.getByLabel("To", { exact: true }).fill("2027-02-12");
    await page.getByLabel("Factor", { exact: true }).fill("2");
    await press(page, "Save promotion");
    await expect(page.getByRole("status").filter({ hasText: "Promotion saved." })).toBeVisible();
    await kept(page, "Save promotion");
    await press(page, "Undo");
    await expect(page.getByRole("status").filter({ hasText: "Promotion removed." })).toBeVisible();
    await kept(page, "Undo");
    // the form is emptied by a save, so the promotion is typed again
    await page.getByLabel("From", { exact: true }).fill("2027-02-10");
    await page.getByLabel("To", { exact: true }).fill("2027-02-12");
    await page.getByLabel("Factor", { exact: true }).fill("2");
    await press(page, "Save promotion");
    await expect(page.getByRole("status").filter({ hasText: "Promotion saved." })).toBeVisible();
    await press(page, /Remove promotion: .*2027-02-10/);
    await expect(page.getByRole("status").filter({ hasText: "Promotion removed." })).toBeVisible();
    await kept(page, "Remove promotion");

    let release: () => void = () => undefined;
    const held = new Promise<void>((resolve) => (release = resolve));
    await page.route("**/api/calls/exportPurchaseOrders", async (route) => {
      await held;
      await route.continue();
    });
    await press(page, "CSV for Acme Goods");
    await said(page, "Making the file.");
    await press(page, "Stop");
    await kept(page, "Stop");
    release();
    await page.unrouteAll({ behavior: "wait" });
    await press(page, "Sign out");
    await kept(page, "Sign out");
  });

  test("Reports: Enter in Month, attach, Remove file, export, Stop", async ({ page }) => {
    await page.goto("/reports");
    await signIn(page, KEY_B);
    await kept(page, "Use key");
    await page.getByLabel("Month", { exact: true }).fill("2026-10");
    const download = page.waitForEvent("download");
    await page.getByLabel("Month", { exact: true }).press("Enter");
    await download;
    await said(page, "Saved report-bravo-2026-10.csv");
    await kept(page, "Enter in Month");

    if (process.env.E2E_S3_UP) {
      await page.getByLabel("Source document").focus();
      await page.getByLabel("Source document").setInputFiles({ name: "stock.csv", mimeType: "text/csv", buffer: Buffer.from("a,b\n1,2\n") });
      await said(page, "Attached stock.csv.");
      await kept(page, "choosing a file");
      await press(page, "Remove file");
      await kept(page, "Remove file");
    }

    let release: () => void = () => undefined;
    const held = new Promise<void>((resolve) => (release = resolve));
    await page.route("**/api/calls/export*", async (route) => {
      await held;
      await route.continue();
    });
    await press(page, "Export report");
    await said(page, "Making the file.");
    await press(page, "Stop");
    await said(page, "Export stopped. No file was saved.");
    await kept(page, "Stop");
    release();
    await page.unrouteAll({ behavior: "wait" });
  });

  test("Signing: a box left empty is focused, a request is made and Try again recovers", async ({ page }) => {
    let broken = true;
    const row = { id: PENDING, document_name: "Terms.txt", signer_name: "Dana Whitfield", signer_email: "dana@example.com", status: "pending", created_at: "2026-11-20T08:00:00Z", expires_at: "2030-01-01T08:00:00Z", signed_at: null, client_link: `${PORTAL}/sign/${PENDING}` };
    await stub(page, (path) => {
      if (path === "me") return { body: { role: "operator" } };
      if (path !== "esign/requests") return undefined;
      return broken ? { status: 503, body: { detail: "OperationalError" } } : { body: { requests: [row], ...row } };
    });
    await page.goto("/signing");
    await signIn(page, "aah_browser_test_key");
    broken = false;
    await press(page, "Try again");
    await kept(page, "Try again");
    await press(page, "Create signing request");
    await expect(page.getByLabel(/Document, up to 5 MB/)).toBeFocused();
    await page.getByLabel(/Document, up to 5 MB/).setInputFiles({ name: "Terms.txt", mimeType: "text/plain", buffer: Buffer.from("terms") });
    await page.getByLabel("Signer's name").fill("Dana Whitfield");
    await page.getByLabel("Signer's email").fill("dana@example.com");
    await press(page, "Create signing request");
    await said(page, "Request made for Dana Whitfield.");
    await expect(page.locator(".ok-note code")).toHaveText(row.client_link);
    await kept(page, "Create signing request");
  });

  test("the client portal: a wrong key, sign in, a refused signature, signing and sign out", async ({ page, context, browserName }) => {
  await keepPortalCookies(context, browserName, PORTAL);
    await page.goto(PORTAL);
    await page.getByLabel("Viewer key").fill("aah_not_a_key_at_all_0000");
    await page.getByLabel("Viewer key").press("Enter");
    await expect(page.getByRole("alert").filter({ hasText: "does not open this portal" })).toBeVisible();
    await expect(page.getByLabel("Viewer key")).toBeFocused();
    await kept(page, "a wrong key");

    await page.getByLabel("Viewer key").fill(KEY_A);
    await page.getByLabel("Viewer key").press("Enter");
    await expect(page.getByRole("heading", { name: "Alpha Outfitters", level: 1 })).toBeVisible();

    await page.goto(`${PORTAL}/sign/${PENDING}`);
    // a second run of this file against the same stand-in finds the request signed already
    if (await page.getByLabel("Type your full name").count()) {
      await page.getByLabel("Type your full name").fill("Dana Whitfeld");
      await page.getByRole("checkbox").check();
      await press(page, "Sign");
      await expect(page.getByLabel("Type your full name")).toBeFocused();
      await expect(page.getByLabel("Type your full name")).toHaveAttribute("aria-invalid", "true");
      await expect(page.getByLabel("Type your full name")).toHaveAccessibleDescription("The typed name is not the signer's name.");
      await kept(page, "a refused signature");
      await page.getByLabel("Type your full name").fill("Dana Whitfield");
      await press(page, "Sign");
      await expect(page.locator(".ok-note")).toBeFocused();
      await kept(page, "a signature");
    }

    await page.goto(PORTAL);
    await press(page, "Sign out");
    await expect(page.getByLabel("Viewer key")).toBeFocused();
    await kept(page, "portal Sign out");
  });
});
