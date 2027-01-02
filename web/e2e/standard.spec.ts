// OBSERVE-OK: a Playwright test; every action is followed by an assertion on what the page shows or what the download holds, and each test ends with a screenshot.
/**
 * The dashboard as a person meets it, in a real browser: the first run, a wait, a failure and the way back from it, sorting and
 * downloading, what a reload keeps, undoing, keyboard use and a phone screen. The dashboard's own figures come from stand-in
 * answers here, so the FastAPI backend is not needed; the Inventory and Reports steps use the real test database.
 */
import { readFileSync } from "node:fs";
import { expect, test, type Page, type Route } from "@playwright/test";
import { KEY_A_OPERATOR, KEY_B } from "../tests/fixtures";
import { planRunsAgain } from "./plan";

const API = "http://127.0.0.1:8000/api";

type Reply = { status?: number; body: unknown };
const CORS = { "access-control-allow-origin": "*", "access-control-allow-headers": "*", "access-control-allow-methods": "GET,POST,OPTIONS" };

const point = (observed_on: string, metric_key: string, value_numeric: number, currency: string | null) => ({ observed_on, metric_key, value_numeric, currency });
const POINTS = [
  point("2026-11-01", "orders", 5, null),
  point("2026-11-01", "gross_sales", 10_000, "USD"),
  point("2026-11-02", "orders", 9, null),
  point("2026-11-02", "gross_sales", 4_000, "USD"),
];
const RUN = { connection_id: "c1", trigger: "manual", started_at: "2026-11-02T03:04:05Z", finished_at: null, rows_written: 4, api_calls: 2, throttle_waits: 0 };

const ANSWERS: Record<string, Reply> = {
  kpis: { body: { window_days: 7, metrics: [], points: POINTS, last_synced_at: "2026-11-02T03:04:05Z" } },
  connections: { body: { connections: [{ id: "c1", platform: "shopify", external_account: "shop.example", display_name: "Main shop", status: "active", token_expires_at: null }] } },
  runs: {
    body: {
      runs: [
        { id: "r1", status: "success", error_detail: null, ...RUN },
        { id: "r2", status: "failed", error_detail: "store said no", ...RUN },
      ],
    },
  },
  sync: { body: { accepted: true, queued_at: "2026-11-03T00:00:00Z" } },
  me: { body: { role: "admin" } },
};

/** Stand in for the backend. `answer` may replace any reply, or hold it. */
async function backend(page: Page, answer: (name: string, route: Route) => Promise<Reply | undefined> = async () => undefined): Promise<string[]> {
  const asked: string[] = [];
  await page.route(`${API}/**`, async (route) => {
    if (route.request().method() === "OPTIONS") return route.fulfill({ status: 204, headers: CORS });
    const url = new URL(route.request().url());
    const name = url.pathname.split("/")[2] ?? "";
    asked.push(`${name}${url.search}`);
    const reply = (await answer(name, route)) ?? ANSWERS[name] ?? { status: 404, body: { detail: "not found" } };
    await route.fulfill({ status: reply.status ?? 200, headers: CORS, contentType: "application/json", body: JSON.stringify(reply.body) });
  });
  return asked;
}

async function signIn(page: Page, key = "aah_browser_test_key"): Promise<void> {
  await page.getByLabel("API key").fill(key);
  await page.getByLabel("API key").press("Enter");
  await expect(page.getByText("Signed in with an API key.")).toBeVisible();
}

const byDay = (page: Page) => page.getByRole("region", { name: "Daily figures, scrollable" });
const firstDay = (page: Page) => byDay(page).locator("tbody tr").first().locator("th").first();

test.describe("The dashboard, to the standard", () => {
  test.afterEach(async ({ page }, testInfo) => {
    await page.screenshot({ path: testInfo.outputPath("final.png"), fullPage: true });
  });

  test("a first visit says what to do, asks the backend nothing and raises no error", async ({ page }) => {
    const asked = await backend(page);
    await page.goto("/");
    await expect(page.locator(".steps li")).toHaveCount(3);
    await expect(page.getByText("show here once you add your key above")).toBeVisible();
    await expect(page.locator(".error")).toHaveCount(0);
    expect(asked).toEqual([]);

    await page.getByLabel("API key").fill("short");
    await page.getByLabel("API key").press("Enter");
    await expect(page.getByRole("alert").filter({ hasText: "That key is too short." })).toBeVisible();
    await signIn(page);
    await expect(byDay(page)).toBeVisible();
  });

  test("on a phone the day stays put while the figures of the day table are scrolled", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await backend(page);
    await page.goto("/");
    await signIn(page);
    const before = (await firstDay(page).boundingBox())?.x;
    const moved = await byDay(page).evaluate((el) => {
      el.scrollLeft = el.scrollWidth;
      return el.scrollLeft;
    });
    expect(moved, "the table is wider than the phone").toBeGreaterThan(0);
    expect((await firstDay(page).boundingBox())?.x).toBeCloseTo(before ?? 0, 0);
  });

  test("the account is named, the trend is drawn against the days before and today is marked as not over", async ({ page }) => {
    const on = (day: number) => `2026-11-${String(day).padStart(2, "0")}`;
    const orders = (from: number, count: number, each: number) => Array.from({ length: count }, (_, i) => point(on(from + i), "orders", each, null));
    await backend(page, async (name) => {
      if (name === "me") return { body: { role: "viewer", account: "Alpha Outfitters", slug: "alpha" } };
      if (name !== "kpis") return undefined;
      return { body: { window_days: 7, metrics: [], points: [...orders(8, 7, 3), ...orders(15, 1, 1)], earlier_points: orders(1, 7, 2), today: on(15), last_synced_at: "2026-11-15T03:04:05Z" } };
    });
    await page.goto("/");
    await signIn(page);
    await expect(page.getByText("Account: Alpha Outfitters.")).toBeVisible();
    await expect(page.locator(".card").filter({ has: page.getByText("Orders", { exact: true }) })).toContainText("The last 7 full days: 21, up 50% on the 7 days before");
    await expect(page.getByRole("img", { name: "Orders by day. Most: 3 on 2026-11-09." })).toBeVisible();
    await expect(page.locator(".trend-bar.partial").first()).toBeAttached();
    await expect(firstDay(page)).toContainText("today, so far");
  });

  test("a wait is shown until the figures arrive", async ({ page }) => {
    let release: () => void = () => undefined;
    const held = new Promise<void>((resolve) => (release = resolve));
    await backend(page, async (name) => {
      if (name === "kpis") await held;
      return undefined;
    });
    await page.goto("/");
    await signIn(page);
    await expect(page.getByRole("main").getByText("Loading the stored figures.")).toBeVisible();
    await expect(page.locator(".card[aria-busy='true']").first()).toContainText("loading");
    await expect(page.locator(".waiting").getByText("Still working")).toBeVisible({ timeout: 10_000 });
    release();
    await expect(byDay(page)).toBeVisible();
    await expect(page.locator(".waiting")).toHaveCount(0);
  });

  test("a server fault is said plainly and Try again recovers", async ({ page }) => {
    let broken = true;
    await backend(page, async (name) => (name === "kpis" && broken ? { status: 503, body: { detail: "OperationalError" } } : undefined));
    await page.goto("/");
    await signIn(page);
    await expect(page.locator(".error")).toContainText("The server could not answer (error 503).");
    await expect(page.locator(".error")).not.toContainText("OperationalError");
    broken = false;
    await page.getByRole("button", { name: "Try again" }).click();
    await expect(byDay(page)).toBeVisible();
    await expect(page.locator(".error")).toHaveCount(0);
  });

  test("a refused key says to sign out and enter it again", async ({ page }) => {
    await backend(page, async () => ({ status: 401, body: { detail: "invalid credentials" } }));
    await page.goto("/");
    await page.getByLabel("API key").fill("aah_browser_test_key");
    await page.getByLabel("API key").press("Enter");
    // on the page itself: the same sentence is also put in the region a screen reader hears
    await expect(page.getByRole("main").getByText("The saved API key was not accepted.")).toBeVisible();
    await expect(page.getByText("Signed in")).toHaveCount(0);
    await expect(page.getByText("No syncs recorded yet.")).toHaveCount(0);
    await expect(page.locator(".error")).toContainText("That API key was not accepted (invalid credentials). Sign out, then enter it again.");
  });

  test("the days sort by column and download as a CSV file", async ({ page }) => {
    await backend(page);
    await page.goto("/");
    await signIn(page);
    await expect(firstDay(page)).toHaveText("2026-11-02"); // newest first
    await byDay(page).getByRole("button", { name: "Gross sales" }).click();
    await expect(firstDay(page)).toHaveText("2026-11-01"); // most sold first
    await byDay(page).getByRole("button", { name: "Gross sales" }).press("Enter");
    await expect(firstDay(page)).toHaveText("2026-11-02");

    const [download] = await Promise.all([page.waitForEvent("download"), page.getByRole("button", { name: "Download CSV" }).click()]);
    expect(download.suggestedFilename()).toBe("analytics-by-day-7-days.csv");
    const lines = readFileSync(await download.path(), "utf8").trimEnd().split("\r\n");
    expect(lines[0]).toBe("day,orders,gross_sales,refunds,net_sales,avg_order_value,customers,currency,note");
    expect(lines[1]).toContain("2026-11-02,9,40.00,");
  });

  test("the range and connection are kept over a reload, and only failed syncs can be shown", async ({ page }) => {
    const asked = await backend(page);
    await page.goto("/");
    await signIn(page);
    await page.getByRole("button", { name: "30 days" }).click();
    await page.getByLabel("Connection").selectOption("c1");
    await expect.poll(() => asked).toContain("kpis?days=30&connection_id=c1");
    await page.reload();
    await expect(page.getByRole("button", { name: "30 days" })).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByLabel("Connection")).toHaveValue("c1");

    const log = page.getByRole("region", { name: "Sync log, scrollable" });
    await expect(log.locator("tbody tr")).toHaveCount(2);
    await page.getByLabel("Only the 1 that failed").check();
    await expect(log.locator("tbody tr")).toHaveCount(1);
    await expect(log).toContainText("store said no");
  });

  test("Sync now waits for the run, loads the figures itself and says it is done", async ({ page }) => {
    const done = { id: "r3", status: "succeeded", error_detail: null, ...RUN, started_at: "2026-11-03T00:00:01Z" };
    let synced = false;
    const asked = await backend(page, async (name) => {
      if (name === "sync") synced = true;
      return name === "runs" && synced ? { body: { runs: [done] } } : undefined;
    });
    await page.goto("/");
    await signIn(page);
    await expect(byDay(page)).toBeVisible();
    await expect(page.getByText("Your role: admin.")).toBeVisible();
    await page.getByRole("button", { name: "Sync now" }).press("Enter");
    const before = asked.filter((a) => a.startsWith("kpis")).length;
    await expect(page.getByRole("status")).toContainText("Updated just now.");
    await expect(page.getByRole("button", { name: "Sync now" })).toBeFocused();
    await expect.poll(() => asked.filter((a) => a.startsWith("kpis")).length).toBeGreaterThan(before);
  });

  test("an empty window offers the widest one", async ({ page }) => {
    const asked = await backend(page, async (name) => (name === "kpis" ? { body: { window_days: 7, metrics: [], points: [], last_synced_at: null } } : undefined));
    await page.goto("/");
    await signIn(page);
    await page.getByRole("button", { name: "Show 90 days" }).click();
    await expect.poll(() => asked).toContain("kpis?days=90");
    await expect(page.getByRole("button", { name: "Show 90 days" })).toHaveCount(0);
  });

  test("Inventory: search is kept over a reload, a promotion can be undone and cancelling an order asks first", async ({ page }) => {
    await planRunsAgain();
    await page.goto("/inventory");
    await signIn(page, KEY_B);
    const table = page.getByRole("region", { name: "Planning table" });
    await page.getByLabel("Find").fill("loaf");
    await expect(table.getByRole("row", { name: /Bravo Loaf/ })).toBeVisible();
    await page.getByLabel("Find").fill("zzzz");
    await expect(page.getByText("No variant matches.")).toBeVisible();
    await page.reload();
    await expect(page.getByLabel("Find")).toHaveValue("zzzz");
    await page.getByRole("button", { name: "Show everything" }).click();
    await expect(table.getByRole("row", { name: /Bravo Loaf/ })).toBeVisible();

    await expect(page.getByText("The factor is above 0 and at most 20.")).toBeVisible();
    await page.getByLabel("From", { exact: true }).fill("2030-01-10");
    await page.getByLabel("To", { exact: true }).fill("2030-01-12");
    await page.getByLabel("Factor", { exact: true }).fill("2");
    await page.getByRole("button", { name: "Save promotion" }).click();
    await expect(page.getByRole("status")).toContainText("Promotion saved.");
    // pressed far down the page, the answer is still on screen
    await expect(page.locator(".ok-note")).toBeInViewport();
    await page.getByRole("button", { name: "Undo" }).click();
    await expect(page.getByRole("status")).toContainText("Promotion removed.");

    await page.getByRole("button", { name: "Sign out" }).click();
    await signIn(page, KEY_A_OPERATOR);
    // a shortage is said in a word as well as in red
    await expect(table.getByRole("row", { name: /Studio Tee/ })).toContainText("5.0 short");
    // a file being made says so and can be stopped; nothing is saved when it arrives afterwards
    let release: () => void = () => undefined;
    const held = new Promise<void>((resolve) => (release = resolve));
    await page.route("**/api/calls/exportPurchaseOrders", async (route) => {
      await held;
      await route.continue();
    });
    const saved: string[] = [];
    page.on("download", (d) => saved.push(d.suggestedFilename()));
    await page.getByRole("button", { name: "CSV for Acme Goods" }).click();
    await expect(page.getByRole("main").getByText("Making the file.")).toBeVisible();
    await page.getByRole("button", { name: "Stop" }).click();
    await expect(page.getByRole("status")).toContainText("Stopped. No file was saved.");
    release();
    await page.unrouteAll({ behavior: "wait" });
    await page.getByRole("button", { name: "Create order for Acme Goods" }).click();
    await expect(page.getByRole("status")).toContainText("Draft order made for Acme Goods");
    const draft = page.locator('.inv-order[data-testid^="order-"]').filter({ hasText: "Draft" });
    await expect(draft).toHaveCount(1);
    await draft.getByRole("button", { name: "Cancel order" }).click();
    await expect(draft.getByRole("alertdialog")).toContainText("It cannot be reopened.");
    await page.keyboard.press("Escape");
    await expect(draft.getByRole("alertdialog")).toHaveCount(0);
    await expect(draft.getByRole("button", { name: "Cancel order for Acme Goods" })).toBeFocused();
    await draft.getByRole("button", { name: "Cancel order" }).click();
    await draft.getByRole("button", { name: "Yes, cancel order" }).click();
    await expect(draft).toHaveCount(0);
    expect(saved, "the stopped file was not saved").toEqual([]);
  });

  test("a deleted preset comes back with Undo, and two cannot share a name", async ({ page }) => {
    await page.goto("/reports");
    await signIn(page, KEY_B);
    const list = page.getByRole("list", { name: "Saved presets" });
    await page.getByLabel("Preset name").fill("Month end");
    await page.getByRole("button", { name: "Save preset" }).click();
    await expect(list).toContainText("Month end");
    await page.getByLabel("Preset name").fill("month end");
    await page.getByRole("button", { name: "Save preset" }).click();
    await expect(page.getByRole("alert").filter({ hasText: "month end already exists." })).toBeVisible();

    await page.getByRole("button", { name: "Delete Month end" }).press("Enter");
    await expect(list).not.toContainText("Month end");
    await expect(page.getByText("Deleted Month end.")).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(list).not.toContainText("Month end");
    await page.keyboard.press("Tab");
    await expect(page.getByRole("button", { name: "Undo" })).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(list).toContainText("Month end");
    await expect(list.locator(":focus")).toBeVisible();
    await page.getByRole("button", { name: "Delete Month end" }).click();
    await expect(page.getByTestId("sync-status")).toHaveText("Everything is synced.", { timeout: 60_000 });
  });

  test("on a phone the variant names stay while a wide table is scrolled, and it says there is more", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto("/inventory");
    await signIn(page, KEY_A_OPERATOR);
    for (const name of ["Short variants, scrollable", "All variants, scrollable"]) {
      const holder = page.getByRole("region", { name });
      const first = holder.locator("tbody th:first-child").first();
      await expect(first).toBeVisible();
      const before = (await first.boundingBox())?.x;
      await holder.evaluate((el) => (el.scrollLeft = el.scrollWidth));
      expect((await first.boundingBox())?.x, name).toBeCloseTo(before ?? 0, 0);
    }
    await expect(page.getByText("Scroll the table sideways for more columns.").first()).toBeVisible();
    await page.setViewportSize({ width: 1280, height: 900 });
    await expect(page.getByText("Scroll the table sideways for more columns.").first()).toBeHidden();
  });

  test("a notice stuck to the top never covers the control the keyboard moves back to", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 600 });
    await page.goto("/inventory");
    await signIn(page, KEY_A_OPERATOR);
    await page.getByRole("button", { name: "Download workbook" }).click();
    await expect(page.getByRole("status")).toContainText("Saved inventory-plan");
    await page.getByRole("button", { name: "Save promotion" }).focus();
    for (let step = 0; step < 14; step += 1) {
      await page.keyboard.press("Shift+Tab");
      const covered = await page.evaluate(() => {
        const at = document.activeElement?.getBoundingClientRect();
        const notice = document.querySelector(".answers .ok-note")?.getBoundingClientRect();
        if (!at || !notice) return "nothing to measure";
        // a whole table taking the focus is taller than any notice, so it cannot be hidden by one
        if (at.height > window.innerHeight / 2) return "";
        return at.top < notice.bottom && at.bottom > notice.top && at.left < notice.right && at.right > notice.left ? (document.activeElement?.outerHTML.slice(0, 120) ?? "") : "";
      });
      expect(covered, `step ${step}`).toBe("");
    }
  });

  test("on the narrowest phone every Inventory cell can be seen whole", async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 700 });
    await page.goto("/inventory");
    await signIn(page, KEY_A_OPERATOR);
    for (const name of ["Short variants, scrollable", "All variants, scrollable"]) {
      const holder = page.getByRole("region", { name });
      await expect(holder.locator("tbody td").first()).toBeVisible();
      const hidden = await holder.evaluate((el) =>
        [...el.querySelectorAll<HTMLElement>("tbody tr:first-child > *")]
          .filter((cell) => {
            cell.scrollIntoView({ block: "center", inline: "start" });
            const box = cell.getBoundingClientRect();
            const view = el.getBoundingClientRect();
            const atStart = document.elementFromPoint(Math.max(box.left, view.left) + 3, box.top + 3);
            return box.width > el.clientWidth + 1 || !(atStart && cell.contains(atStart));
          })
          .map((cell) => cell.textContent),
      );
      expect(hidden, name).toEqual([]);
    }
  });

  test("in the dark the grey hint in a box can still be read", async ({ page }) => {
    await page.emulateMedia({ colorScheme: "dark" });
    await page.goto("/inventory");
    await signIn(page, KEY_A_OPERATOR);
    await expect(page.getByLabel("Find")).toBeVisible();
    const ratios = await page.evaluate(() => {
      const channel = (v: number) => (v / 255 <= 0.03928 ? v / 255 / 12.92 : Math.pow((v / 255 + 0.055) / 1.055, 2.4));
      const light = (rgb: string) => {
        const [r, g, b] = (rgb.match(/[\d.]+/g) ?? []).map(Number);
        return 0.2126 * channel(r ?? 0) + 0.7152 * channel(g ?? 0) + 0.0722 * channel(b ?? 0);
      };
      return [...document.querySelectorAll<HTMLInputElement>("input[placeholder]")].map((input) => {
        const text = light(getComputedStyle(input, "::placeholder").color);
        const back = light(getComputedStyle(input).backgroundColor);
        return (Math.max(text, back) + 0.05) / (Math.min(text, back) + 0.05);
      });
    });
    expect(ratios.length).toBeGreaterThan(0);
    for (const ratio of ratios) expect(ratio).toBeGreaterThanOrEqual(4.5);
  });

  test("Reports has a heading for each of its two parts", async ({ page }) => {
    await page.goto("/reports");
    await expect(page.getByRole("heading", { name: "Export a report", level: 2 })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Saved presets", level: 2 })).toBeVisible();
  });

  test("a wrong address offers a way back, and the Reports page links to Inventory", async ({ page }) => {
    const answer = await page.goto("/no-such-page");
    expect(answer?.status()).toBe(404);
    for (const name of ["Dashboard", "Inventory", "Reports"]) await expect(page.getByRole("link", { name })).toBeVisible();
    await page.goto("/reports");
    await page.getByRole("link", { name: "Inventory" }).click();
    await expect(page.getByRole("heading", { name: "Inventory", level: 1 })).toBeVisible();
  });

  test("keyboard focus is drawn, and no page scrolls sideways on a phone", async ({ page }) => {
    await backend(page);
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto("/");
    // WebKit's Tab passes links by, so its first stop is the key box, which is drawn after the page loads
    await page.waitForLoadState("networkidle");
    await page.keyboard.press("Tab");
    await expect(page.locator(":focus-visible")).toHaveCSS("outline-style", "solid");
    await signIn(page, KEY_A_OPERATOR);
    for (const path of ["/", "/inventory", "/reports"]) {
      await page.goto(path);
      await expect(page.getByText("Signed in with an API key.")).toBeVisible();
      if (path === "/") await expect(byDay(page)).toBeVisible();
      if (path === "/inventory") await expect(page.getByTestId("plan-date")).toBeVisible();
      expect(await page.evaluate(() => document.documentElement.scrollWidth), `${path} is wider than the screen`).toBeLessThanOrEqual(390);
      await page.screenshot({ path: test.info().outputPath(`phone${path.replace("/", "-")}.png`), fullPage: true });
    }
  });

  test("two kept accounts leave no page wider than the narrowest phone, and the button that drops a line stands clear of its box", async ({ page }) => {
    await backend(page);
    await page.setViewportSize({ width: 320, height: 700 });
    await page.goto("/");
    await signIn(page, KEY_A_OPERATOR);
    await page.evaluate((key) => {
      const own = { key, name: "Alpha Outfitters", slug: "alpha", role: "operator" };
      const other = { key: "aah_other_client_key", name: "A client whose trading name runs on and on, Incorporated", slug: "other", role: "viewer" };
      window.localStorage.setItem("apiClients", JSON.stringify([own, other]));
    }, KEY_A_OPERATOR);
    for (const path of ["/", "/inventory", "/reports"]) {
      await page.goto(path);
      await expect(page.getByRole("combobox", { name: "Client" })).toBeVisible();
      expect(await page.evaluate(() => document.documentElement.scrollWidth), `${path} is wider than the screen`).toBeLessThanOrEqual(320);
    }
    await page.goto("/inventory");
    await expect(page.getByTestId("plan-date")).toBeVisible();
    const gap = await page.evaluate(() => {
      const cell = document.createElement("div");
      cell.className = "inv-order";
      cell.innerHTML = '<input class="inv-qty"><button type="button" class="linkish inv-drop">Remove</button>';
      document.querySelector("main")?.append(cell);
      const [box, button] = [...cell.children].map((c) => c.getBoundingClientRect());
      // beside the box or under it, there is room between the two
      return Math.max(button.left - box.right, button.top - box.bottom);
    });
    expect(gap).toBeGreaterThanOrEqual(12);
  });
});
