// Live smoke of a deployed dashboard with the public demo key: every page the navigation links to must load with data,
// and every export format must download a real file, with the summary off and on.
//
//   SMOKE_URL=https://... node web/scripts/live-smoke.mjs
//
// For a preview set API_ORIGIN_AS to the origin the API allows (a preview has its own, which the API refuses).
// The preview must be reachable without a login. Exit 0 when every check passed, 1 otherwise.
import { readFileSync } from "node:fs";
import { chromium } from "@playwright/test";

const base = (process.env.SMOKE_URL ?? "").replace(/\/+$/, "").split("?")[0];
if (!base) {
  console.error("set SMOKE_URL to the deployed dashboard");
  process.exit(2);
}
const api = process.env.API_ORIGIN ?? "https://analytics-hub-api.onrender.com";

let failures = 0;
function check(name, ok, detail = "") {
  if (!ok) failures += 1;
  console.log(`${ok ? "ok  " : "FAIL"} ${name}${detail ? `: ${detail}` : ""}`);
}

/** Poll the page until `done` answers something truthy, for at most `seconds`; the free backend may be waking up. */
async function until(page, seconds, done) {
  for (let i = 0; i < seconds * 4; i += 1) {
    const value = await done();
    if (value) return value;
    await page.waitForTimeout(250);
  }
  return null;
}

const body = (page) => page.locator("body").innerText();
const alertText = async (page) => (await page.locator('[role="alert"]').allInnerTexts()).join(" ").replace(/\s+/g, " ").trim();

async function useDemoKey(page) {
  const demo = page.getByRole("button", { name: /demo key/i });
  if (await demo.count()) await demo.first().click();
}

const browser = await chromium.launch({ headless: true });
try {
  const context = await browser.newContext({ acceptDownloads: true });
  if (process.env.API_ORIGIN_AS) {
    await context.route(`${api}/**`, async (route) => {
      const response = await route.fetch({ headers: { ...route.request().headers(), origin: process.env.API_ORIGIN_AS } });
      await route.fulfill({ response, headers: { ...response.headers(), "access-control-allow-origin": base } });
    });
  }
  const page = await context.newPage();
  page.setDefaultTimeout(8000);
  const downloads = [];
  page.on("download", (d) => downloads.push(d));
  const broken = [];
  page.on("pageerror", (e) => broken.push(e.message.slice(0, 120)));

  await page.goto(`${base}/`, { waitUntil: "domcontentloaded" });
  const loaded = await until(page, 20, () => page.locator("header a[href='/reports']").count());
  check("the dashboard itself loads", Boolean(loaded), loaded ? "" : new URL(page.url()).pathname);
  if (!loaded) throw new Error("this is not the dashboard (a login wall?), so nothing else was checked");
  await until(page, 10, () => page.getByRole("button", { name: /demo key/i }).count());
  await useDemoKey(page);
  // each card is its name, its figure and then a sentence comparing it with the period before, so the two are read apart
  const figures = await until(page, 120, async () => {
    const text = await body(page);
    const orders = /ORDERS\s+([\d,]+)/i.exec(text);
    const gross = /GROSS SALES\s+(\S*\d)/i.exec(text);
    return orders && gross ? `orders ${orders[1]}, gross sales ${gross[1]}` : null;
  });
  check("dashboard shows figures", Boolean(figures), figures ?? ((await alertText(page)) || `after 120 s the page read: ${(await body(page)).replace(/\s+/g, " ").slice(0, 300)}`));

  const links = await page.locator("header a[href^='/']").evaluateAll((as) => [...new Set(as.map((a) => a.getAttribute("href")))]);
  check("navigation has a Reports link", links.includes("/reports"), links.join(" "));

  for (const link of links.filter((l) => l !== "/reports")) {
    const res = await page.goto(base + link, { waitUntil: "domcontentloaded" });
    await useDemoKey(page);
    // Data means rows in a table, or entries in one of the record lists. An empty page or list says so in its own words.
    const empty = async () => /No \w[\w ]{0,40} (is|are) (stored|listed|connected)|No \w[\w ]{0,40} has been made yet|Nothing (has been|is) \w+ yet|No data/i.exec(await body(page))?.[0] ?? "";
    const entries = () => page.locator("tbody tr, ul.signing-list > li").count();
    await until(page, 60, async () => (await entries()) || (await empty()) || (await alertText(page)));
    const rows = await entries();
    const problem = (await alertText(page)) || (await empty());
    check(`${link} works with data`, res.status() === 200 && rows > 0 && !problem, problem || `http ${res.status()}, ${rows} rows`);
    if (link !== "/inventory") continue;
    // every file the page offers a viewer: the workbook (made by the API) and the purchase order drafts
    for (const label of [/^Download workbook$/, /^All suppliers, CSV$/, /^All suppliers, Excel$/, /^CSV for /, /^Excel for /, /^Sheets paste for /]) {
      const offer = page.getByRole("button", { name: label }).first();
      const name = `${link} ${label.source.replace(/[\^$]/g, "").trim()}`;
      if (!(await offer.count())) {
        check(name, false, "no such button");
        continue;
      }
      await until(page, 30, () => offer.isEnabled());
      const before = downloads.length;
      await offer.click();
      // the Sheets paste goes to the clipboard and the page says so; a browser that refuses that gets the file
      const copied = () => page.getByRole("status").filter({ hasText: "Copied" }).count();
      await until(page, 70, async () => downloads.length > before || (await copied()) || (await alertText(page)));
      if (downloads.length === before && (await copied())) {
        check(name, true, "copied to the clipboard");
        continue;
      }
      const got = downloads.length > before ? readFileSync(await downloads[downloads.length - 1].path()) : null;
      check(name, Boolean(got && got.length > 20), got ? `${downloads[downloads.length - 1].suggestedFilename()}, ${got.length} bytes` : (await alertText(page)) || "no file after 70 s");
    }
  }

  await page.goto(`${base}/reports`, { waitUntil: "domcontentloaded" });
  await until(page, 30, () => page.getByRole("switch").count());
  await useDemoKey(page);
  const toggle = page.getByRole("switch");
  const button = page.locator("button[type=submit]").first();
  for (const summary of [false, true]) {
    for (const format of ["csv", "xlsx", "pdf"]) {
      const name = `${format} export, summary ${summary ? "on" : "off"}`;
      await until(page, 100, () => button.isEnabled());
      // the last answer was scrolled into view. A person scrolls back up by hand, which tells the page to stop holding its place; a
      // scripted click alone does not, so for a second the page would pull the open menu out of the window.
      await page.mouse.wheel(0, -5000);
      await page.waitForTimeout(300);
      await page.getByRole("combobox", { name: "Format" }).click();
      await page.getByRole("option", { name: { csv: "CSV", xlsx: "Excel (.xlsx)", pdf: "PDF" }[format] }).click();
      if (((await toggle.getAttribute("aria-checked")) === "true") !== summary) await toggle.click();
      const before = downloads.length;
      const started = Date.now();
      await button.click();
      await until(page, 100, async () => downloads.length > before || (await alertText(page)).includes("Could not export"));
      const seconds = Math.round((Date.now() - started) / 100) / 10;
      if (downloads.length === before) {
        check(name, false, (await alertText(page)) || "no file after 100 s");
        continue;
      }
      const bytes = readFileSync(await downloads[downloads.length - 1].path());
      const real = format === "csv" ? /(^|\n)total,/.test(bytes.toString("utf8")) : format === "pdf" ? bytes.subarray(0, 5).toString() === "%PDF-" : bytes.subarray(0, 2).toString() === "PK";
      const source = format === "csv" && summary ? (/summary_source,(\w+)/.exec(bytes.toString("utf8"))?.[1] ?? "none") : "";
      check(name, real && source !== "none", `${bytes.length} bytes in ${seconds} s${source ? `, summary ${source}` : ""}`);
      if (summary) check(`${name} answers within 60 s`, seconds <= 60, `${seconds} s`);
    }
  }
  check("no page errors", broken.length === 0, broken.join(" ; "));
} finally {
  await browser.close();
}
console.log(failures ? `${failures} check(s) failed` : "all checks passed");
process.exit(failures ? 1 : 0);
