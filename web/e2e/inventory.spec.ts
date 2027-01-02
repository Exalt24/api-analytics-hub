// OBSERVE-OK: a Playwright test; every action is followed by an assertion on what the page shows or what the download holds, and each test ends with a screenshot.
/**
 * Drives the built dashboard in Chromium: open Inventory, sign in with a key, read the exceptions and the planning table, filter it, download a purchase order draft
 * and read it back, and see that a viewer key is offered nothing it would be refused. The expected figures are literals from tests/fixtures.ts (the stored plan).
 */
import { readFileSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";
import { KEY_A, KEY_A_OPERATOR, KEY_B } from "../tests/fixtures";
import { readCsv, readXlsx } from "../tests/readback";
import { planRunsAgain } from "./plan";

async function openInventory(page: Page, key: string): Promise<void> {
  await page.goto("/");
  await page.getByRole("link", { name: "Inventory" }).click();
  await expect(page.getByRole("heading", { name: "Inventory", level: 1 })).toBeVisible();
  await page.getByLabel("API key").fill(key);
  await page.getByRole("button", { name: "Use key" }).click();
  await expect(page.getByText("Signed in with an API key.")).toBeVisible();
  await expect(page.getByTestId("plan-date")).toBeVisible();
}

test.describe("Inventory page on the built dashboard", () => {
  test.afterEach(async ({ page }, testInfo) => {
    await page.screenshot({ path: testInfo.outputPath("final.png"), fullPage: true });
  });

  test("shows the stored plan: summary, exceptions with their kind, and the planning table", async ({ page }) => {
    await openInventory(page, KEY_A);
    await expect(page.getByTestId("plan-date")).toContainText("Plan for 2026-11-24, Alpha Outfitters.");
    await page.getByText("2 alerts raised so far").click();
    await expect(page.locator(".inv-alerts li")).toHaveCount(2);
    const summary = page.getByRole("region", { name: "Summary" });
    await expect(summary).toContainText("Variants");
    await expect(summary.locator(".card").filter({ hasText: "Shortages" })).toContainText("2");
    await expect(summary.locator(".card").filter({ hasText: "To reorder" })).toContainText("2");

    const exceptions = page.getByRole("region", { name: "Exceptions" });
    await expect(exceptions.getByRole("row")).toHaveCount(3); // the header and two shortages
    await expect(exceptions.getByRole("row", { name: /Wool Sock - Large/ })).toContainText("Out of stock");
    await expect(exceptions.getByRole("row", { name: /Studio Tee/ })).toContainText("Cover under lead time");
    await expect(exceptions.getByRole("row", { name: /Studio Tee/ })).toContainText("9 days");
    await expect(exceptions.getByRole("row", { name: /Studio Tee/ })).toContainText("60");

    const table = page.getByRole("region", { name: "Planning table" });
    const tee = table.getByRole("row", { name: /Studio Tee/ });
    await expect(tee).toContainText("Best seller");
    await expect(tee).toContainText("$1,000.00");
    await expect(tee).toContainText("2.00");
    await expect(tee.getByText("20 of 28 days counted; 8 out of stock, 0 assumed on sale")).toBeVisible();
    await expect(table.getByRole("row", { name: /Enamel Mug/ })).toContainText("No supplier set");
    await expect(page.getByText("Bravo Loaf")).toHaveCount(0); // another tenant's variant never appears
  });

  test("the filter narrows the table to best sellers, rising and slow movers", async ({ page }) => {
    await openInventory(page, KEY_A);
    const table = page.getByRole("region", { name: "Planning table" });
    await page.getByLabel("Show").selectOption("rising");
    await expect(table.getByRole("row")).toHaveCount(2); // header and the rising cap
    await expect(table.getByRole("row", { name: /Cap - Red/ })).toContainText("Rising");
    await page.getByLabel("Show").selectOption("slow_mover");
    await expect(table.getByRole("row", { name: /Wool Hat/ })).toContainText("Slow mover");
    await page.getByLabel("Show").selectOption("short");
    await expect(table.getByRole("row")).toHaveCount(3);
    await page.getByLabel("Show").selectOption("all");
    await expect(table.getByRole("row")).toHaveCount(6);
  });

  test("downloads one supplier's purchase order draft, reads back the file and copies the other to the clipboard", async ({ page, context, browserName }) => {
    // only Chromium takes these permissions; the other engines keep what is written, to be read back below
    if (browserName === "chromium") await context.grantPermissions(["clipboard-read", "clipboard-write"]);
    else
      await page.addInitScript(() => {
        let kept = "";
        Object.defineProperty(navigator, "clipboard", { value: { writeText: async (text: string) => void (kept = text), readText: async () => kept } });
      });
    await openInventory(page, KEY_A);
    const card = page.getByTestId("po-Acme Goods");
    await expect(card).toContainText("Lead time 9 days, expected 2026-12-03, $480.00");
    await expect(card).toContainText("60 x Studio Tee (TEE-1)");
    const [download] = await Promise.all([page.waitForEvent("download"), card.getByRole("button", { name: "CSV for Acme Goods" }).click()]);
    expect(download.suggestedFilename()).toBe("purchase-orders-2026-11-24-acme-goods.csv");
    expect(readCsv(readFileSync(await download.path()))).toEqual([
      ["supplier", "expected_on", "sku", "description", "quantity", "unit_cost", "line_total", "currency"],
      ["Acme Goods", "2026-12-03", "TEE-1", "Studio Tee", "60", "8.00", "480.00", "USD"],
    ]);
    await expect(page.getByRole("status")).toContainText("Saved purchase-orders-2026-11-24-acme-goods.csv");

    const borealis = page.getByTestId("po-Borealis Textiles");
    await expect(borealis).toContainText("1 line without a unit cost, left out of the total.");
    await borealis.getByRole("button", { name: "Sheets paste for Borealis Textiles" }).click();
    await expect(page.getByRole("status")).toContainText("Copied");
    const pasted = await page.evaluate(() => navigator.clipboard.readText());
    expect(pasted.replaceAll("\r", "").trimEnd().split("\n")[1]).toBe("Borealis Textiles\t2026-12-24\tSOCK-L\tWool Sock - Large\t120\t\t\tUSD");
  });

  test("a viewer key sees its role and no button that would be refused", async ({ page }) => {
    await openInventory(page, KEY_A);
    await expect(page.getByText("Your role: viewer.")).toBeVisible();
    await expect(page.getByText("A viewer key reads and downloads only")).toBeVisible();
    await expect(page.getByRole("button", { name: "CSV for Acme Goods" })).toBeVisible();
    await expect(page.getByRole("button", { name: /^(Create order|Save promotion|Place order|Record receipt|Cancel order|Save date|Remove)/ })).toHaveCount(0);
  });

  test("a refused promotion field is named and focused, and an entered promotion can be removed later", async ({ page }) => {
    await openInventory(page, KEY_A_OPERATOR);
    await page.getByRole("button", { name: "Save promotion" }).click();
    await expect(page.getByRole("alert").filter({ hasText: "From: Choose the start date." })).toBeVisible();
    await expect(page.getByLabel("From", { exact: true })).toBeFocused();
    await expect(page.getByLabel("From", { exact: true })).toHaveAttribute("aria-invalid", "true");
    // exact: no API runs for this page here, so the suppliers read fails and offers its own, separately named button
    await expect(page.getByRole("button", { name: "Try again", exact: true })).toHaveCount(0);

    await page.getByLabel("From", { exact: true }).fill("2030-01-10");
    await page.getByLabel("To", { exact: true }).fill("2030-01-12");
    await page.getByLabel("Factor", { exact: true }).fill("0");
    await page.getByRole("button", { name: "Save promotion" }).click();
    await expect(page.getByRole("alert").filter({ hasText: "Factor: The factor must be above 0" })).toBeVisible();
    await page.getByLabel("Factor", { exact: true }).fill("2");
    await page.getByRole("button", { name: "Save promotion" }).click();
    await expect(page.getByRole("status")).toContainText("Promotion saved.");

    // Undo is gone after a reload: the list is where the wrong one is taken out
    await page.reload();
    const entered = page.getByRole("button", { name: /Remove promotion: .*2030-01-10 to 2030-01-12/ });
    await expect(entered).toHaveCount(1);
    await entered.click();
    await expect(page.getByRole("status")).toContainText("Promotion removed.");
    await expect(entered).toHaveCount(0);
    // the notice, not its button: a second press of Enter or Space must do nothing
    await expect(page.locator(".ok-note").filter({ hasText: "Promotion removed." })).toBeFocused();
    await page.keyboard.press("Tab");
    await expect(page.getByRole("button", { name: "Undo" })).toBeFocused();
  });

  test("a key with nothing to order says so, and another tenant's page shows only its own plan", async ({ page }) => {
    await openInventory(page, KEY_B);
    await expect(page.getByTestId("plan-date")).toContainText("Bravo Bakery");
    await expect(page.getByText("Nothing needs ordering from a supplier.")).toBeVisible();
    await expect(page.getByRole("region", { name: "Planning table" }).getByRole("row", { name: /Bravo Loaf/ })).toBeVisible();
    await expect(page.getByText("Studio Tee")).toHaveCount(0);
  });

  test("an operator makes an order from the draft, places it, receives it in parts, is refused an over-receipt and finishes it", async ({ page }) => {
    await openInventory(page, KEY_A_OPERATOR);
    await page.getByTestId("po-Acme Goods").getByRole("button", { name: "Create order for Acme Goods" }).click();
    await expect(page.getByRole("status")).toContainText("Draft order made for Acme Goods");
    const orders = page.getByRole("region", { name: "Purchase orders" });
    // the browsers share one database, so an order an earlier browser made is also on the page: follow this one by its id
    const draft = orders.locator('.inv-order[data-testid^="order-"]').filter({ hasText: "Draft" });
    await expect(draft).toHaveCount(1);
    const order = page.getByTestId((await draft.getAttribute("data-testid")) ?? "");
    await expect(order).toContainText("Not placed yet");
    await expect(order).toContainText("$480.00");
    await expect(order.getByRole("row", { name: /Studio Tee/ })).toContainText("60");
    await expect(order.getByRole("button", { name: "Place order" })).toBeVisible();
    await expect(order.getByRole("button", { name: "Record receipt" })).toHaveCount(0); // nothing is received on a draft

    await order.getByRole("button", { name: "Place order" }).click();
    await expect(order.getByRole("alertdialog")).toContainText("Place this order with Acme Goods?");
    await order.getByRole("button", { name: "Yes, place order" }).click();
    await expect(order.getByRole("heading")).toBeFocused();
    await expect(order).toContainText(/Ordered \d{4}-\d{2}-\d{2}, expected \d{4}-\d{2}-\d{2}/);
    await expect(order.getByRole("button", { name: "Place order" })).toHaveCount(0);
    await expect(order.getByRole("button", { name: "Mark shipped" })).toBeVisible();

    await expect(order.getByLabel("Expected date for Acme Goods")).toHaveValue(/^\d{4}-\d{2}-\d{2}$/); // the field shows the date the lead time gave
    await order.getByLabel("Expected date for Acme Goods").fill("2030-01-15");
    await order.getByRole("button", { name: "Save date" }).click();
    await expect(order).toContainText("expected 2030-01-15");

    await order.getByLabel("Received for TEE-1").fill("25");
    await order.getByRole("button", { name: "Record receipt" }).click();
    await expect(order.getByRole("alertdialog")).toContainText("Record 25 units as received?");
    await order.getByRole("button", { name: "Yes, record receipt" }).click();
    await expect(order).toContainText("Partly received");
    await expect(order.getByRole("row", { name: /Studio Tee/ })).toContainText("25");
    await expect(order.getByRole("row", { name: /Studio Tee/ })).toContainText("35"); // still open

    await order.getByLabel("Received for TEE-1").fill("36");
    await order.getByRole("button", { name: "Record receipt" }).click();
    await expect(order.getByRole("alert")).toContainText('35 still to come, so 36 is too many. To record it anyway, tick "Accept more than ordered"');
    await expect(order.getByLabel("Received for TEE-1")).toBeFocused();
    await expect(order.getByLabel("Received for TEE-1")).toHaveAttribute("aria-invalid", "true");
    await expect(order.getByRole("alertdialog")).toHaveCount(0);
    await expect(order.getByRole("row", { name: /Studio Tee/ })).toContainText("35"); // the refusal recorded nothing

    await order.getByLabel("Accept more than ordered").check();
    await order.getByRole("button", { name: "Record receipt" }).click();
    await order.getByRole("button", { name: "Yes, record receipt" }).click();
    await expect(order).toContainText("accepted over");
    await expect(order.locator(".inv-tag.po-received")).toHaveText("Received");
    await expect(order.getByRole("button", { name: "Record receipt" })).toHaveCount(0); // a received order takes no more
    await expect(order.getByRole("button", { name: "Cancel order" })).toHaveCount(0);
  });

  test("the quantity to order is on screen beside the name, and a table that runs off says so", async ({ page }) => {
    await page.setViewportSize({ width: 1366, height: 768 });
    await openInventory(page, KEY_A);
    const table = page.getByRole("region", { name: "Planning table" });
    const holder = page.getByRole("region", { name: "All variants, scrollable" });
    const [column, frame] = [await holder.getByRole("columnheader", { name: "Order", exact: true }).boundingBox(), await holder.boundingBox()];
    expect((column?.x ?? 9999) + (column?.width ?? 0)).toBeLessThanOrEqual((frame?.x ?? 0) + (frame?.width ?? 0));
    const runsOff = await holder.evaluate((el) => el.scrollWidth > el.clientWidth);
    await expect(table.getByText("Scroll the table sideways for more columns.")).toBeVisible({ visible: runsOff });
  });

  test("a placed order's table stays inside its card, every receive box on screen at 1280 and at 390", async ({ page }) => {
    await planRunsAgain();
    await openInventory(page, KEY_A_OPERATOR);
    const orders = page.getByRole("region", { name: "Purchase orders" });
    const live = orders.locator('.inv-order[data-testid^="order-"]').filter({ has: page.getByRole("button", { name: "Record receipt" }) });
    // two placed orders, so two cards compete for one row
    for (const supplier of ["Acme Goods", "Borealis Textiles"]) {
      await page.getByTestId(`po-${supplier}`).getByRole("button", { name: `Create order for ${supplier}` }).click();
      const draft = orders.locator('.inv-order[data-testid^="order-"]').filter({ hasText: "Draft" });
      await expect(draft).toHaveCount(1);
      const card = page.getByTestId((await draft.getAttribute("data-testid")) ?? "");
      await card.getByRole("button", { name: "Place order" }).click();
      await card.getByRole("button", { name: "Yes, place order" }).click();
      await expect(card.getByRole("button", { name: "Record receipt" })).toBeVisible();
    }
    await expect(live).toHaveCount(2);
    // the fixtures' product names are short; a real one is this long
    // one element at a time: Firefox crashes the page on evaluateAll over a list filtered by role
    for (const cell of await live.locator("tbody th:first-child").all()) await cell.evaluate((c, name) => (c.textContent = name), "Heavyweight Pullover Hoodie - Charcoal Grey / Extra Large");

    const measureOne = (card: Element) => {
      const table = card.querySelector("table") as HTMLElement;
      const holder = table.parentElement as HTMLElement;
      const edge = card.getBoundingClientRect().right;
      return {
        tablePastCard: Math.max(0, Math.round(table.getBoundingClientRect().right - edge)),
        holderPastCard: Math.max(0, Math.round(holder.getBoundingClientRect().right - edge)),
        hidden: holder.scrollWidth - holder.clientWidth,
        scrolls: getComputedStyle(holder).overflowX === "auto",
      };
    };
    const measure = async () => Promise.all((await live.all()).map((card) => card.evaluate(measureOne)));

    await page.setViewportSize({ width: 1280, height: 900 });
    for (const card of await measure()) {
      expect.soft(card.tablePastCard, "1280: the table, Receive included, ends inside the card").toBe(0);
      expect.soft(card.hidden, "1280: nothing is hidden behind a scroll").toBeLessThanOrEqual(0);
    }

    await page.setViewportSize({ width: 390, height: 844 });
    for (const card of await measure()) {
      expect.soft(card.holderPastCard, "390: what holds the table ends inside the card").toBe(0);
      expect.soft(card.hidden, "390: nothing is hidden behind a scroll").toBeLessThanOrEqual(0);
    }
    for (const box of await live.getByRole("spinbutton").all()) {
      const at = await box.boundingBox();
      expect.soft((at?.x ?? 0) + (at?.width ?? 999), "390: a receive box is on screen").toBeLessThanOrEqual(390);
    }
    expect.soft(await page.evaluate(() => document.documentElement.scrollWidth), "390: the page itself does not scroll sideways").toBeLessThanOrEqual(390);

    // leave no open order behind: another browser run shares this database
    for (let left = 2; left > 0; left -= 1) {
      await live.first().getByRole("button", { name: "Cancel order" }).click();
      await expect(live).toHaveCount(left); // nothing is cancelled until the second press
      await live.first().getByRole("button", { name: "Yes, cancel order" }).click();
      await expect(live).toHaveCount(left - 1);
    }
  });

  test("downloads the plan workbook through the backend with the key and the promotion settings", async ({ page, request }) => {
    await openInventory(page, KEY_A);
    await page.getByLabel("Promotion factor").fill("1.5");
    await page.getByLabel("Promotion from").fill("2026-12-01");
    await page.getByLabel("Promotion to").fill("2026-12-07");
    const [download] = await Promise.all([page.waitForEvent("download"), page.getByRole("button", { name: "Download workbook" }).click()]);
    expect(download.suggestedFilename()).toBe("inventory-plan-2026-11-24.xlsx");
    const book = await readXlsx(readFileSync(await download.path()));
    expect(book.sheets["Plan"]?.[0]).toEqual(["SKU", "Daily velocity", "Doubled"]);
    await expect(page.getByRole("status")).toContainText("Saved inventory-plan-2026-11-24.xlsx");
    const log = (await (await request.get("http://127.0.0.1:4011/__log")).json()) as { url: string; authorization: string }[];
    const last = log[log.length - 1];
    expect(last?.url).toBe("/api/inventory/workbook?promo_factor=1.5&promo_from=2026-12-01&promo_to=2026-12-07");
    expect(last?.authorization).toBe(`Bearer ${KEY_A}`);

    await page.getByLabel("Promotion factor").fill("0");
    await page.getByRole("button", { name: "Download workbook" }).click();
    await expect(page.getByRole("alert").filter({ hasText: "The promotion factor must be above 0" })).toBeVisible();
  });
});
