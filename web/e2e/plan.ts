import pg from "pg";
import { ADMIN_DSN, withDatabase } from "../tests/db-build";

/**
 * The plan is worked out again, as a new run would leave it: orders placed before now are already part of it. Without this, an order one test places is taken off what
 * the next test is offered to order.
 */
export async function planRunsAgain(): Promise<void> {
  const client = new pg.Client({ connectionString: withDatabase(ADMIN_DSN, "analytics_web_e2e") });
  await client.connect();
  try {
    await client.query("update inventory_plan_run set created_at = clock_timestamp()");
  } finally {
    await client.end();
  }
}

/** One statement on the browser test's own database, for a state no screen makes. */
export async function onDatabase(query: string, values: unknown[] = []): Promise<void> {
  const client = new pg.Client({ connectionString: withDatabase(ADMIN_DSN, "analytics_web_e2e") });
  await client.connect();
  try {
    await client.query(query, values);
  } finally {
    await client.end();
  }
}
