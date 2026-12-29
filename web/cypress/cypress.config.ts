/**
 * Cypress drives the BUILT dashboard's main page (`npm run build`, then `next start -p 3100` in web/) against a REAL API and database: FastAPI on 127.0.0.1:8000 with
 * DASHBOARD_ORIGIN=http://localhost:3100, over the invented figures `python seed_demo.py` loads. The keys that script prints go in as CYPRESS_ADMIN_KEY and CYPRESS_VIEWER_KEY.
 * The reports and inventory pages have their own browser tests in web/e2e (Playwright).
 */
import { defineConfig } from "cypress";

export default defineConfig({
  e2e: {
    baseUrl: "http://localhost:3100",
    specPattern: "e2e/**/*.cy.ts",
    supportFile: false,
    defaultCommandTimeout: 10_000,
  },
  video: false,
  screenshotsFolder: "screenshots",
  downloadsFolder: "downloads",
});
