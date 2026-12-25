// The web app's two local proof suites, run by the deploy proof (webapp_proof.json). The missing-database skips are
// turned into failures here, so a proof can never pass without a database: `docker compose --profile s3 up -d --wait db s3` first.
//
//   node web/scripts/proof.mjs rls    tenant isolation under forced row level security
//   node web/scripts/proof.mjs e2e    build the dashboard and drive it in Chromium
import { spawnSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const web = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const env = { ...process.env, WEB_REQUIRE_DB: "1", WEB_REQUIRE_S3: "1", E2E_BROWSERS: process.env.E2E_BROWSERS ?? "chromium" };

const suites = {
  rls: [["vitest", "run", "tests/tenant-isolation.test.ts"]],
  e2e: [["next", "build"], ["playwright", "test"]],
};
const steps = suites[process.argv[2]];
if (!steps) {
  console.error("usage: node web/scripts/proof.mjs rls|e2e");
  process.exit(2);
}
for (const [tool, ...args] of steps) {
  const result = spawnSync(`npx ${tool} ${args.join(" ")}`, { cwd: web, env, shell: true, stdio: "inherit" });
  if (result.status !== 0) process.exit(result.status ?? 1);
}
