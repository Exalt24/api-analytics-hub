// OBSERVE-OK: a Playwright test; every action is followed by an assertion on what the page shows.
/**
 * What only a real layout can show: that a control reached by the keyboard, the sentence beside it and the answer to a press are whole and on
 * the screen. jsdom has no sizes, so these are not in the Vitest suite.
 */
import { expect, test, type Locator, type Page, type Route } from "@playwright/test";
import { KEY_A_OPERATOR } from "../tests/fixtures";
import { onDatabase, planRunsAgain } from "./plan";
import { persistedAfter } from "./idb";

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
    await expect.poll(() => outside(page.getByText("Order 1003 is taken off this list and no longer followed, and the customer's email is erased from it."), wrap)).toBeLessThanOrEqual(1);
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

test("the room kept above a control reached by Tab is as tall as the answer pinned there, on a narrow screen", async ({ page }) => {
  await planRunsAgain();
  await page.setViewportSize({ width: 320, height: 568 });
  await page.goto("/inventory");
  await signIn(page, KEY_A_OPERATOR);
  await page.getByRole("button", { name: "Recalculate plan" }).click();
  await expect(page.locator(".answers :is(.ok-note, .error)").first()).toBeVisible();
  // a notice with a refusal under it, or a long file name, wraps far past two lines at this width
  await page.addStyleTag({ content: ".answers :is(.ok-note, .error) { min-height: 190px }" });
  await page.getByRole("heading", { name: "Planning table" }).evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
  const short = () =>
    page.evaluate(() => {
      const answers = document.querySelector(".answers") as HTMLElement;
      // the answers stick 8 pixels under the top of the window
      return answers.offsetHeight + 8 - parseFloat(getComputedStyle(document.documentElement).scrollPaddingTop);
    });
  await expect.poll(short).toBeLessThanOrEqual(0);
});

test("the sentence of an open two press box wraps in any table cell, head or body",async ({ page }) => {
  await page.goto("/");
  await page.getByLabel("API key").waitFor();
  const wraps = await page.evaluate(() => {
    const box = '<details class="ask" open><summary>Remove</summary><p>It is taken off this list and no longer followed.</p></details>';
    document.body.insertAdjacentHTML("beforeend", `<div class="table-wrap"><table><thead><tr><th>${box}</th></tr></thead><tbody><tr><th>${box}</th><td>${box}</td></tr></tbody></table></div>`);
    return [...document.querySelectorAll("details.ask p")].map((p) => getComputedStyle(p).whiteSpace);
  });
  expect(wraps).toEqual(["normal", "normal", "normal"]);
});

/** Long enough in every column that the table only just fits a desktop window. */
const LONG = { ...SHIPMENT, task_id: "86b4x9k2m", task_status: "waiting on the carrier", note: "The carrier has not scanned it since the 2nd" };

for (const name of ["Edit order 1003", "Remove order 1003"]) {
  test(`opening "${name}" keeps the order number whole and the table inside its frame`, async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await stub(page, (path) => (path === "me" ? { role: "admin" } : path === "shipments" ? { shipments: [LONG] } : undefined));
    await page.goto("/operations");
    await signIn(page, "aah_browser_test_key");
    const wrap = page.getByRole("region", { name: "Followed orders, scrollable" });
    await page.locator(`summary[aria-label="${name}"]`).focus();
    await page.keyboard.press("Enter");
    await page.keyboard.press("Tab");
    await expect.poll(() => outside(wrap.getByRole("rowheader", { name: "1003" }), wrap)).toBeLessThanOrEqual(1);
    expect(await wrap.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
  });
}

test("what a signing request came to is on the screen after Enter, at 200% zoom", async ({ page }) => {
  await page.setViewportSize({ width: 640, height: 400 });
  const row = { id: "r1", document_name: "contract.txt", signer_name: "Ben Cruz", signer_email: "ben@example.test", status: "pending", created_at: "2026-12-01T00:00:00Z", expires_at: "2026-12-08T00:00:00Z", signed_at: null, client_link: "http://acme.localhost:3101/sign/r1" };
  await stub(page, (path, method) => {
    if (path === "me") return { role: "admin" };
    if (path === "esign/requests") return method === "POST" ? row : { requests: [] };
    return undefined;
  });
  await page.goto("/signing");
  await signIn(page, "aah_browser_test_key");
  const days = page.getByLabel(/Days to sign/);
  const press = async () => {
    await days.focus();
    await days.evaluate((el) => window.scrollBy(0, el.getBoundingClientRect().bottom - window.innerHeight));
    await page.keyboard.press("Enter");
  };
  await press();
  await expect(page.locator("#signing-problem")).toBeInViewport({ ratio: 1 });
  await page.locator('input[type="file"]').setInputFiles({ name: "contract.txt", mimeType: "text/plain", buffer: Buffer.from("We agree.") });
  await page.getByLabel("Signer's name").fill("Ben Cruz");
  await page.getByLabel("Signer's email").fill("ben@example.test");
  await press();
  await expect(page.getByText("Request made for Ben Cruz.", { exact: true })).toBeInViewport({ ratio: 1 });
});

test("a page moved on while a slow send is on its way is left where it was put", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 400 });
  const consents = Array.from({ length: 30 }, (_, i) => ({ number: `+1555020${String(i).padStart(4, "0")}`, sender: "*", opted_in: true, at: "2026-12-01T00:00:00Z", source: "web form", evidence: "", marketing: false }));
  const overview = {
    can_send: true, brands: [{ brand_id: "acme", type: "low_volume_standard", status: "verified", tax_id: "12-345" }],
    campaigns: [{ campaign_id: "visits", brand_id: "acme", use_case: "reminders", marketing: false, status: "approved", opt_out_reply: "stop", help_reply: "help" }],
    numbers: [], opt_ins: 30, opt_outs: 0, consents, messages: [], inbound: [], older_texts: false, older_replies: false,
  };
  let answer: () => void = () => undefined;
  const held = new Promise<void>((resolve) => (answer = resolve));
  await stub(page, (path, method) => {
    if (path === "me") return { role: "admin" };
    if (path === "sms") return overview;
    if (path === "sms/numbers" && method === "POST") return { number: "+15550100009" };
    return undefined;
  });
  await page.route(`${API}/sms/numbers`, async (route) => {
    if (route.request().method() === "POST") await held;
    await route.fallback();
  });
  await page.goto("/texting");
  await signIn(page, "aah_browser_test_key");
  const box = page.getByLabel("Sending number");
  await box.fill("+15550100009");
  await box.press("Enter");
  const before = await page.evaluate(() => window.scrollY);
  // by the wheel: Firefox does not scroll the page on PageDown while the box has the cursor
  await page.mouse.wheel(0, 300);
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThan(before + 100);
  // the keyboard's scroll is over before the answer is let through
  await page.waitForTimeout(600);
  const moved = await page.evaluate(() => window.scrollY);
  answer();
  await expect(page.locator(".ok-note").filter({ hasText: "+15550100009" })).toBeAttached();
  await page.waitForTimeout(400);
  expect(Math.abs((await page.evaluate(() => window.scrollY)) - moved)).toBeLessThanOrEqual(2);
});

const RECEIPT = {
  id: "r1", name: "taxi.png", source: "upload", fields: { TOTAL: { amount: "4.00", confidence: 99 } }, problems: [],
  status: "ok", filed_path: null, filed_link: null, filing_problem: null, vendor: "Taxi Co", receipt_date: "2026-12-20", currency: "USD", readable: true, created_at: "2026-12-30T00:00:00Z",
};

for (const size of [{ width: 1280, height: 800 }, { width: 390, height: 800 }]) {
  test(`reading the folder and downloading the receipts are two links apart, at ${size.width}`, async ({ page }) => {
    await page.setViewportSize(size);
    await stub(page, (path) => (path === "me" ? { role: "admin", downloads: true } : path === "receipts" ? { receipts: [RECEIPT], skipped: [] } : undefined));
    await page.goto("/operations");
    await signIn(page, "aah_browser_test_key");
    const read = page.getByRole("button", { name: "Read the Dropbox folder now" });
    const csv = page.getByRole("button", { name: "Download the receipts as CSV" });
    await expect(csv).toBeVisible();
    const [a, b] = [(await read.boundingBox())!, (await csv.boundingBox())!];
    const apart = Math.max(b.x - (a.x + a.width), b.y - (a.y + a.height));
    expect(apart).toBeGreaterThanOrEqual(8);
  });
}

const PROPERTY = "sc-domain:acmeoutdoorsupply.com";

// a name nobody typed (a Search Console property is listed by its address), and the longest one the Name box takes, with nowhere to break
for (const [what, name] of [["a property address", null], ["a 120 character name", "n".repeat(120)]] as const) {
  test(`${what} in the connection list does not make a phone scroll sideways`, async ({ page }) => {
    await stub(page, (path) => {
      if (path === "me") return { role: "admin" };
      if (path === "connections") return { connections: [{ id: "c1", platform: "gsc", external_account: PROPERTY, display_name: name, status: "active", token_expires_at: null }] };
      if (path === "kpis") return { window_days: 30, metrics: [], points: [], last_synced_at: null, today: "2026-12-30" };
      if (path === "runs") return { runs: [] };
      return undefined;
    });
    for (const width of [320, 375]) {
      await page.setViewportSize({ width, height: 667 });
      await page.goto("/");
      const box = page.getByLabel("API key");
      const listed = page.locator("select option", { hasText: name ?? PROPERTY }).first();
      // the key box can be drawn a moment after the load, and a key already kept shows none, so both are waited for
      await expect(async () => {
        if (await box.isVisible()) await signIn(page, "aah_browser_test_key");
        await expect(listed).toBeAttached({ timeout: 2000 });
      }).toPass({ timeout: 15_000 });
      await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth), { message: `at ${width}` }).toBeLessThanOrEqual(0);
    }
  });
}

/** Puts a control at the foot of the window, where Tab leaves one that was below it. */
const toFoot = (control: Locator) => control.evaluate((el) => window.scrollBy(0, el.getBoundingClientRect().bottom - window.innerHeight));

/** True when the control itself is what is drawn at its middle, and not something lying over it. */
const uncovered = (control: Locator) =>
  control.evaluate((el) => {
    const box = el.getBoundingClientRect();
    return el.contains(document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2));
  });

test("the Use button of a preset is not left under the sentence its press brings", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 500 });
  await stub(page, (path) => (path === "me" ? { role: "admin" } : undefined));
  await page.goto("/reports");
  await signIn(page, KEY_A_OPERATOR);
  // presets are kept on the test server, which every engine and repeat shares, so each run names its own
  const preset = `Alpha ${test.info().project.name} ${Date.now()}`;
  await page.getByLabel("Preset name").fill(preset);
  await page.getByRole("button", { name: "Save preset" }).click();
  await expect(page.getByRole("button", { name: `Use ${preset}` })).toBeVisible();
  // a reload before the write reaches IndexedDB loses it (persist-timing.spec.ts), which a busy machine does
  expect(await persistedAfter(page, preset, 10_000), "the preset never reached IndexedDB").toBeGreaterThanOrEqual(0);
  // read again, so that no sentence is pinned yet
  await page.reload();
  const use = page.getByRole("button", { name: `Use ${preset}` });
  await expect(use).toBeVisible();
  await use.focus();
  await toFoot(use);
  await page.keyboard.press("Enter");
  await expect(page.getByText(`Using ${preset}:`)).toBeVisible();
  await expect.poll(() => uncovered(use)).toBe(true);
});

test("what Send a test came to is on the screen, with the link that was pressed", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 500 });
  const schedule = { email: "owner@example.test", day_of_month: 1, enabled: true };
  await stub(page, (path) => (path === "me" ? { role: "admin" } : path === "reports/schedule" ? { available: true, mail_set: true, schedule, last_sent: null } : undefined));
  await page.route(`${API}/reports/schedule/test`, (route) =>
    route.request().method() === "OPTIONS"
      ? route.fallback()
      : route.fulfill({ status: 424, headers: CORS, contentType: "application/json", body: JSON.stringify({ detail: "The mail server could not be reached or did not accept the message." }) }),
  );
  await page.goto("/reports");
  await signIn(page, KEY_A_OPERATOR);
  const send = page.getByRole("button", { name: `Send a test to ${schedule.email}` });
  await send.focus();
  await toFoot(send);
  await page.keyboard.press("Enter");
  await expect(page.getByRole("alert").filter({ hasText: "mail server" })).toBeInViewport({ ratio: 1 });
  await expect(send).toBeInViewport({ ratio: 1 });
});

/** A name with nowhere to break, as a supplier or an account may be given. */
const UNBROKEN = "HarborTextilesManufacturingCorporationOfCebu";

test("a supplier and an account with unbroken names do not make Inventory scroll sideways on a phone", async ({ page }) => {
  await planRunsAgain();
  const rename = async (from: string, to: string) => {
    await onDatabase("update inventory_supplier set name = replace(name, $1, $2)", [from, to]);
    await onDatabase("update inventory_plan_line set supplier_name = replace(supplier_name, $1, $2)", [from, to]);
    await onDatabase("update tenant set name = replace(name, $1, $2)", from === "Acme Goods" ? ["Alpha", `Alpha${UNBROKEN}`] : [`Alpha${UNBROKEN}`, "Alpha"]);
  };
  await rename("Acme Goods", UNBROKEN);
  // the supplier form reads from the API, which this suite stands in for
  const setup = { suppliers: [{ name: UNBROKEN, lead_time_days: 9 }], products: [{ id: "p1", product_title: "Studio Tee", variant_title: "", sku: "TEE-1", supplier: UNBROKEN }] };
  await stub(page, (path) => (path === "inventory/suppliers" ? setup : undefined));
  try {
    await page.setViewportSize({ width: 320, height: 640 });
    await page.goto("/inventory");
    await signIn(page, KEY_A_OPERATOR);
    await expect(page.getByRole("heading", { name: UNBROKEN })).toBeVisible();
    await page.getByText("Suppliers and lead times", { exact: true }).click();
    await expect(page.getByText("Products ordered from this supplier")).toBeVisible();
    for (const width of [320, 360]) {
      await page.setViewportSize({ width, height: 640 });
      await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth), { message: `at ${width}` }).toBeLessThanOrEqual(0);
    }
    // the product's own name is not squeezed by the supplier said after it: that goes on the next line
    const tick = (await page.locator(".product-list input").boundingBox())!;
    const now = (await page.locator(".product-list .now").boundingBox())!;
    expect(now.y).toBeGreaterThanOrEqual(tick.y + tick.height);
  } finally {
    await rename(UNBROKEN, "Acme Goods");
  }
});

/** Each row of the supplier form's product list that reads wrongly: its box off the first line of its name, or who it is ordered from nearer the next box. */
const misread = (page: Page) =>
  page.evaluate(() => {
    const rows = [...document.querySelectorAll(".product-list label")].map((row) => {
      const walker = document.createTreeWalker(row, NodeFilter.SHOW_TEXT);
      const lines: DOMRect[][] = [];
      for (let node = walker.nextNode(); node; node = walker.nextNode()) {
        if (!node.textContent?.trim()) continue;
        const range = document.createRange();
        range.selectNodeContents(node);
        lines.push([...range.getClientRects()].filter((r) => r.width > 1));
      }
      return { box: row.querySelector("input")!.getBoundingClientRect(), name: lines[0]!, note: lines.slice(1).flat() };
    });
    return rows.flatMap(({ box, name, note }, i) => {
      const [first, last, next] = [name[0]!, name.at(-1)!, rows[i + 1]?.box];
      const beside = box.right <= first.left + 1 && Math.abs(box.top + box.height / 2 - (first.top + first.height / 2)) <= 5;
      const under = note.length && note[0]!.top >= last.bottom - 2;
      const apart = !under || !next || note[0]!.top - last.bottom < next.top - note.at(-1)!.bottom;
      return [...(beside ? [] : [`row ${i}: box not beside its name`]), ...(apart ? [] : [`row ${i}: note nearer the next box`])];
    });
  });

test("on a phone each product's tick box stays beside its own name, and its supplier stays with it", async ({ page }) => {
  await planRunsAgain();
  const products = ["Pullover Hoodie, Grey / M", "Crew Socks 3-pack", "TOTE-NAT_ORGANIC_COTTON_OVERSIZED_2027_EDITION", "Canvas Tote", "Water Bottle 750ml"]
    .map((name, i) => ({ id: `p${i}`, product_title: name, variant_title: "", sku: `SKU-${i}`, supplier: "Harbor Textiles" }));
  await stub(page, (path) => (path === "inventory/suppliers" ? { suppliers: [{ name: "Harbor Textiles", lead_time_days: 9 }], products } : undefined));
  await page.setViewportSize({ width: 320, height: 640 });
  await page.goto("/inventory");
  await signIn(page, KEY_A_OPERATOR);
  await page.getByText("Suppliers and lead times", { exact: true }).click();
  await expect(page.locator(".product-list label")).toHaveCount(products.length);
  for (const width of [320, 360, 375, 390, 1280]) {
    await page.setViewportSize({ width, height: 640 });
    await expect.poll(() => misread(page), { message: `at ${width}` }).toEqual([]);
  }
});

/** Text that reaches past the cell, card or line it belongs to, and so prints over what is beside it. A box that clips or scrolls its own text is left out. */
const printedOver = (page: Page) =>
  page.evaluate(() => {
    const found = new Set<string>();
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      const text = node.textContent?.trim();
      const el = node.parentElement;
      if (!text || !el || !el.checkVisibility() || el.closest("option, svg, script, style")) continue;
      let box: HTMLElement = el;
      while (box.parentElement && getComputedStyle(box).display.startsWith("inline")) box = box.parentElement;
      const cell = el.closest<HTMLElement>("td, th") ?? box;
      if (cell.getBoundingClientRect().width <= 1 || getComputedStyle(cell).overflowX !== "visible") continue;
      const range = document.createRange();
      range.selectNodeContents(node);
      const past = Math.max(0, ...[...range.getClientRects()].map((r) => r.right - cell.getBoundingClientRect().right));
      if (past > 1) found.add(`${cell.tagName.toLowerCase()}.${cell.className} ${Math.round(past)}px: ${text.slice(0, 50)}`);
    }
    return [...found];
  });

/** A SKU and a title as a store may hold them: no space and no hyphen to break at. */
const LONG_SKU = "TEE_BLACK_ORGANIC_COTTON_OVERSIZED_UNISEX_2027_RESTOCK_BATCH_A";

test("a long SKU or product name with nowhere to break is not printed over the next column, on a phone or a laptop", async ({ page }) => {
  await planRunsAgain();
  const rename = async (sku: [string, string], title: [string, string]) => {
    await onDatabase("update inventory_purchase_order_line set sku = $2 where sku = $1", sku);
    for (const table of ["inventory_variant", "inventory_plan_line"]) {
      await onDatabase(`update ${table} set sku = $2 where sku = $1`, sku);
      await onDatabase(`update ${table} set product_title = $2 where product_title = $1`, title);
    }
  };
  await rename(["TEE-1", LONG_SKU], ["Studio Tee", UNBROKEN]);
  await onDatabase("insert into inventory_promo (tenant_id, variant_id, starts_on, ends_on, factor, note, entered_by) select tenant_id, id, '2030-01-01', '2030-01-07', 2, $2, 'browser test' from inventory_variant where sku = $1", [LONG_SKU, LONG_SKU]);
  await stub(page, () => undefined);
  try {
    await page.setViewportSize({ width: 1366, height: 768 });
    await page.goto("/inventory");
    await signIn(page, KEY_A_OPERATOR);
    await expect(page.getByRole("cell", { name: new RegExp(LONG_SKU) }).or(page.getByRole("rowheader", { name: new RegExp(LONG_SKU) })).first()).toBeVisible();
    const create = page.getByRole("button", { name: "Create order for Acme Goods" });
    if (!(await page.locator(".inv-order").count())) await create.click();
    await expect(page.locator(".inv-order").first()).toBeVisible();
    for (const size of [{ width: 1366, height: 768 }, { width: 390, height: 844 }, { width: 320, height: 640 }]) {
      await page.setViewportSize(size);
      await expect.poll(() => printedOver(page), { message: `at ${size.width}` }).toEqual([]);
    }
  } finally {
    await onDatabase("delete from inventory_promo where note = $1", [LONG_SKU]);
    await rename([LONG_SKU, "TEE-1"], [UNBROKEN, "Studio Tee"]);
  }
});

test("a sync answer naming a store with nowhere to break stays inside its place beside the button", async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 768 });
  await stub(page, (path) => (path === "me" ? { role: "admin" } : path === "connections" ? { connections: [] } : path === "kpis" ? { window_days: 30, metrics: [], today: "2026-12-31", last_synced_at: null, points: [] } : undefined));
  await page.goto("/");
  await signIn(page, "aah_browser_test_key");
  const said = page.locator(".sync-msg");
  await expect(said).toBeAttached();
  await said.evaluate((el, words) => {
    el.textContent = words;
  }, `${LONG_SKU} could not be read`);
  await expect.poll(() => printedOver(page)).toEqual([]);
});

test("on a phone the account switcher's word is never broken in the middle, however long the client names are", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 640 });
  await page.goto("/inventory");
  await signIn(page, KEY_A_OPERATOR);
  await expect(page.locator(".keybar")).toBeVisible();
  // the switcher shows only with two clients, so it is put in the key bar as the page would draw it
  const lines = await page.evaluate(() => {
    const label = document.createElement("label");
    label.className = "keybar-client";
    label.append("Client");
    const select = document.createElement("select");
    select.append(new Option("Northwind Outdoor Supply and Hardware Company of the Pacific Northwest (operator)"));
    label.append(select);
    document.querySelector(".keybar")!.append(label);
    const range = document.createRange();
    range.selectNodeContents(label.firstChild!);
    return range.getClientRects().length;
  });
  expect(lines).toBe(1);
});
