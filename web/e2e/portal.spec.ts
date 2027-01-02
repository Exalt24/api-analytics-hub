// OBSERVE-OK: a Playwright test; every action is followed by an assertion on what the page shows or what the download holds, and each test ends with a screenshot.
/**
 * A client's portal on the built app, at `alpha.localhost`: signing in and out stays on the portal, the figures are there to read and download, a signing service
 * that is down is not shown as a missing request, and the signer gets copies of what was signed. The signing backend is a stand-in (e2e/stand-ins/esign.mts);
 * the figures come from the scratch database.
 */
import { readFileSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";
import { KEY_A } from "../tests/fixtures";
import { readCsv } from "../tests/readback";
import { keepPortalCookies } from "./webkit-cookies";

const PORTAL = "http://alpha.localhost:3101";
const PENDING = "11111111-1111-4111-8111-111111111111";
const DOWN = "22222222-2222-4222-8222-222222222222";
const OPEN = "33333333-3333-4333-8333-333333333333";

/** The agency's dashboard must never be what a client is shown. */
async function onThePortal(page: Page): Promise<void> {
  await expect(page.getByRole("button", { name: "Sync now" })).toHaveCount(0);
  await expect(page.getByLabel("API key")).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "Analytics", exact: true })).toHaveCount(0);
  expect(page.url().startsWith(PORTAL), page.url()).toBe(true);
}

async function signIn(page: Page, key = KEY_A): Promise<void> {
  await page.getByLabel("Viewer key").fill(key);
  await page.getByRole("button", { name: "Open portal" }).click();
}

test.describe("the client portal on the built app", () => {
  test.beforeEach(async ({ context, browserName }) => keepPortalCookies(context, browserName, PORTAL));
  test.afterEach(async ({ page }, testInfo) => {
    await page.screenshot({ path: testInfo.outputPath("final.png"), fullPage: true });
  });

  test("a wrong key, sign in, sign out and the link from a signing page all stay on the portal", async ({ page }) => {
    await page.goto(PORTAL);
    await signIn(page, "aah_not_a_key_at_all_0000");
    await expect(page.getByRole("alert").filter({ hasText: "That key does not open this portal." })).toBeVisible();
    await onThePortal(page);
    await signIn(page);
    await expect(page.getByRole("heading", { name: "Alpha Outfitters", level: 1 })).toBeVisible();
    await onThePortal(page);
    await page.getByRole("button", { name: "Sign out" }).click();
    await expect(page.getByLabel("Viewer key")).toBeVisible();
    await onThePortal(page);

    await page.goto(`${PORTAL}/sign/${PENDING}`);
    await page.getByRole("link", { name: "Go to sign in" }).click();
    await signIn(page);
    // signed in from a signing link, the client is back on the document it was for
    await expect(page).toHaveURL(`${PORTAL}/sign/${PENDING}`);
    await expect(page.getByRole("link", { name: "Go to sign in" })).toHaveCount(0);
    await onThePortal(page);
  });

  test("the month's figures are read and downloaded", async ({ page }) => {
    await page.goto(PORTAL);
    await signIn(page);
    await page.getByLabel("Month").selectOption("2026-10");
    await page.getByRole("button", { name: "Show" }).click();
    await expect(page.locator(".card").filter({ hasText: "Gross sales" })).toContainText("$3,722.21");
    await expect(page.locator(".card").filter({ hasText: "Avg order value" })).toContainText("$97.95");
    const [csv] = await Promise.all([page.waitForEvent("download"), page.getByRole("link", { name: "CSV" }).click()]);
    expect(csv.suggestedFilename()).toBe("report-alpha-2026-10.csv");
    expect(readCsv(readFileSync(await csv.path())).at(-1)).toEqual(["total", "38", "3722.21", "35.50", "97.95", "USD"]);
    for (const [name, file] of [["PDF", "report-alpha-2026-10.pdf"], ["Excel", "report-alpha-2026-10.xlsx"]] as const) {
      const [download] = await Promise.all([page.waitForEvent("download"), page.getByRole("link", { name }).click()]);
      expect(download.suggestedFilename()).toBe(file);
    }
  });

  test("a signing service that is down is said as that, with a way to try again", async ({ page }) => {
    await page.goto(PORTAL);
    await signIn(page);
    await expect(page.getByRole("heading", { name: "Alpha Outfitters", level: 1 })).toBeVisible();
    await page.goto(`${PORTAL}/sign/${DOWN}`);
    await expect(page.getByRole("alert").filter({ hasText: "The signing service could not be reached." })).toBeVisible();
    await expect(page.getByText("was not found")).toHaveCount(0);
    await expect(page.getByRole("link", { name: "Try again" })).toBeVisible();
    const answer = await page.goto(`${PORTAL}/sign/${DOWN}/document`);
    expect(answer?.status()).toBe(503);
    await expect(page.getByText("The document could not be fetched just now.")).toBeVisible();
  });

  test("the key box is one line high on a phone and on a desk", async ({ page }) => {
    for (const width of [320, 1280]) {
      await page.setViewportSize({ width, height: 800 });
      await page.goto(PORTAL);
      const box = await page.getByLabel("Viewer key").boundingBox();
      expect(box?.height, `${width} wide`).toBeLessThan(60);
    }
  });

  test("a refused signature is said right above the name box, which is marked in red, on a phone and on a desktop", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 700 });
    await page.goto(PORTAL);
    await signIn(page);
    await expect(page.getByRole("heading", { name: "Alpha Outfitters", level: 1 })).toBeVisible();
    await page.goto(`${PORTAL}/sign/${OPEN}`);
    // the document is read on the page, and the sender is named
    await expect(page.getByRole("region", { name: "The text of Service terms.txt" })).toContainText("the terms");
    await expect(page.getByText("Sent by your agency, who asks you to sign it.")).toBeVisible();
    const box = page.getByLabel("Type your full name");
    const plain = await box.evaluate((el) => getComputedStyle(el).borderTopColor);
    await box.fill("Somebody Else");
    await page.getByRole("checkbox").check();
    await page.getByRole("button", { name: "Sign", exact: true }).click();
    const said = page.getByRole("alert").filter({ hasText: "The typed name is not the signer's name." });
    await expect(said).toBeInViewport();
    const [sentence, field] = [(await said.boundingBox())!, (await box.boundingBox())!];
    expect(field.y).toBeGreaterThanOrEqual(sentence.y + sentence.height);
    // the label sits between the sentence and its box
    expect(field.y - (sentence.y + sentence.height)).toBeLessThan(60);
    await expect(box).toHaveAttribute("aria-invalid", "true");
    await box.blur();
    expect(await box.evaluate((el) => getComputedStyle(el).borderTopColor)).not.toBe(plain);
    // a desktop window left the sentence below it when it was drawn under the box
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto(`${PORTAL}/sign/${OPEN}`);
    await box.fill("Somebody Else");
    await page.getByRole("checkbox").check();
    await page.getByRole("button", { name: "Sign", exact: true }).click();
    await expect(said).toBeInViewport({ ratio: 1 });
    await expect(box).toBeInViewport({ ratio: 1 });
  });

  test("the signer keeps the document and the certificate", async ({ page }) => {
    await page.goto(PORTAL);
    await signIn(page);
    await expect(page.getByRole("heading", { name: "Alpha Outfitters", level: 1 })).toBeVisible();
    await page.goto(`${PORTAL}/sign/${PENDING}`);
    if (await page.getByLabel("Type your full name").count()) {
      await page.getByLabel("Type your full name").fill("Dana Whitfield");
      await page.getByRole("checkbox").check();
      await page.getByRole("button", { name: "Sign", exact: true }).click();
    }
    const [certificate] = await Promise.all([page.waitForEvent("download"), page.getByRole("link", { name: "the certificate", exact: true }).click()]);
    expect(certificate.suggestedFilename()).toBe(`certificate-${PENDING}.txt`);
    expect(readFileSync(await certificate.path(), "utf8")).toBe("SIGNATURE CERTIFICATE\n");
    await page.goto(PORTAL);
    // the reader's own clock, whatever zone the browser running this is in
  await expect(page.getByText(/Sent Nov (19|20|21), 2026, .+\. Signed Nov (20|21|22), 2026, .+\./)).toBeVisible();
  });
});
