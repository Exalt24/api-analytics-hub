/**
 * What is taken back after the stock plan counted it (round 34): a receipt, an order, a promotion. The plan is worked out again at once, and while the planning
 * service cannot be reached the page says which figures still count what was taken back.
 */
import { afterAll, beforeAll, beforeEach, describe, expect, inject, it } from "vitest";
import pg from "pg";
import { removePromotion } from "@/lib/inventory/export";
import { correctReceipt, createOrder, loadOrders, moveOrder, receiveOrder, type OrderView } from "@/lib/inventory/orders";
import { readPlan } from "@/lib/inventory/data";
import { draftSeen, orderSeen } from "@/lib/inventory/seen";
import { toView } from "@/lib/inventory/view";
import { createDb, pgDialect, withTenant, type Db } from "@/lib/server/db";
import { buildDatabase, type Built } from "./db-build";
import { KEY_A, KEY_A_OPERATOR, TENANT_A } from "./fixtures";

const run = describe.skipIf(!inject("adminDsn"));

run("what is taken back after the plan counted it", () => {
  let built: Built;
  let db: Db;
  let admin: pg.Client;
  let asked: string[] = [];
  let answers = true;

  const planning = (async (url: string | URL | Request, init?: RequestInit) => {
    asked.push(`${init?.method} ${String(url)}`);
    if (!answers) throw new Error("connect ECONNREFUSED");
    return new Response(JSON.stringify({ as_of: "2026-11-24", variants: 5 }), { status: 200 });
  }) as typeof fetch;
  const deps = () => ({ db, today: () => "2026-11-24", fetchImpl: planning, apiBase: "http://plan.test" });
  /** The stored plan is now newer than everything done so far. */
  const planRuns = () => admin.query("update inventory_plan_run set created_at = clock_timestamp()");

  const orders = async () => {
    const read = await loadOrders(deps(), { apiKey: KEY_A });
    return read.ok ? read.orders : [];
  };
  const seen = async (id: string) => orderSeen((await orders()).find((o) => o.id === id)!);
  async function placed(): Promise<OrderView> {
    const draftSeenNow = draftSeen(toView(await withTenant(db, TENANT_A, (trx) => readPlan(trx))).orders.find((o) => o.supplier === "Acme Goods")!);
    const made = await createOrder(deps(), { apiKey: KEY_A_OPERATOR, supplier: "Acme Goods", seen: draftSeenNow });
    if (!made.ok) throw new Error(made.message);
    const draft = made.orders.find((o) => o.supplier === "Acme Goods" && o.status === "draft")!;
    const moved = await moveOrder(deps(), { apiKey: KEY_A_OPERATOR, orderId: draft.id, to: "ordered", seen: await seen(draft.id) });
    if (!moved.ok) throw new Error(moved.message);
    return moved.orders.find((o) => o.id === draft.id)!;
  }
  const receiveAll = (o: OrderView) => receiveOrder(deps(), { apiKey: KEY_A_OPERATOR, orderId: o.id, lines: o.lines.map((l) => ({ lineId: l.id, quantity: l.ordered, received: 0 })) });
  const takeBack = (o: OrderView) => correctReceipt(deps(), { apiKey: KEY_A_OPERATOR, orderId: o.id, lineId: o.lines[0]!.id, quantity: o.lines[0]!.ordered, received: o.lines[0]!.ordered });
  const tee = async () => (await withTenant(db, TENANT_A, (trx) => readPlan(trx))).lines.find((l) => l.sku === "TEE-1")!;

  beforeAll(async () => {
    built = await buildDatabase("analytics_web_gap34_test", { loginRole: false });
    db = createDb(pgDialect(built.adminDsn, 4));
    admin = new pg.Client({ connectionString: built.adminDsn });
    await admin.connect();
    // stock was read from the store yesterday, so what is received today is counted on top of it
    await admin.query("insert into inventory_snapshot (tenant_id, variant_id, observed_on, available, synced_at) select tenant_id, id, '2026-11-24', 10, now() - interval '1 day' from inventory_variant where tenant_id = $1", [TENANT_A]);
  });

  beforeEach(async () => {
    asked = [];
    answers = true;
    for (const o of await orders()) {
      if (["draft", "ordered", "confirmed", "shipped"].includes(o.status)) await moveOrder(deps(), { apiKey: KEY_A_OPERATOR, orderId: o.id, to: "cancelled", seen: orderSeen(o) });
    }
    await planRuns();
    asked = [];
  });

  afterAll(async () => {
    await admin.end();
    await db.destroy();
  });

  it("works the plan out again when a receipt it counted is taken back", async () => {
    const order = await placed();
    await receiveAll(order);
    await planRuns();
    const taken = await takeBack(order);
    expect(taken).toMatchObject({ ok: true, replanned: true });
    expect(asked).toEqual(["POST http://plan.test/api/inventory/plan"]);
  });

  it("says how much the plan still counts as on hand while it cannot be worked out again", async () => {
    const order = await placed();
    await receiveAll(order);
    await planRuns();
    answers = false;
    expect(await takeBack(order)).toMatchObject({ ok: true, replanned: false });
    expect((await tee()).takenBackSince).toBe(order.lines[0]!.ordered);
    // once it has run again there is nothing to say
    await planRuns();
    expect((await tee()).takenBackSince).toBeUndefined();
  });

  it("has nothing to work out again for a receipt that came in and went out since the plan ran", async () => {
    const order = await placed();
    await planRuns();
    await receiveAll(order);
    const taken = await takeBack(order);
    expect(taken.ok && taken.replanned).toBeUndefined();
    expect(asked).toEqual([]);
    expect((await tee()).takenBackSince).toBeUndefined();
  });

  it("works the plan out again when an order it counted as on the way is cancelled, and not for one it never saw", async () => {
    const counted = await placed();
    // the plan run after it was placed, counting it as on the way
    await admin.query("update inventory_plan_line l set inbound_source = 'orders', incoming = $1 from inventory_variant v where v.id = l.variant_id and v.sku = 'TEE-1' and l.tenant_id = $2", [counted.lines[0]!.ordered, TENANT_A]);
    await planRuns();
    const gone = await moveOrder(deps(), { apiKey: KEY_A_OPERATOR, orderId: counted.id, to: "cancelled", seen: await seen(counted.id) });
    expect(gone).toMatchObject({ ok: true, replanned: true });
    expect(asked).toHaveLength(1);
    await planRuns();
    asked = [];
    const fresh = await placed();
    const unseen = await moveOrder(deps(), { apiKey: KEY_A_OPERATOR, orderId: fresh.id, to: "cancelled", seen: await seen(fresh.id) });
    expect(unseen.ok && unseen.replanned).toBeUndefined();
    expect(asked).toEqual([]);
  });

  it("works the plan out again when a promotion it was worked out with is removed", async () => {
    const enter = async () =>
      (await admin.query("insert into inventory_promo (tenant_id, starts_on, ends_on, factor, entered_by) values ($1, '2026-12-01', '2026-12-07', 2, 'test') returning id::text", [TENANT_A])).rows[0].id as string;
    const before = await enter();
    await planRuns();
    expect(await removePromotion(deps(), { apiKey: KEY_A_OPERATOR, promoId: before })).toMatchObject({ ok: true, replanned: true });
    expect(asked).toHaveLength(1);
    asked = [];
    await planRuns();
    const after = await enter();
    const removed = await removePromotion(deps(), { apiKey: KEY_A_OPERATOR, promoId: after });
    expect(removed.ok && removed.replanned).toBeUndefined();
    expect(asked).toEqual([]);
    answers = false;
    const kept = await enter();
    await planRuns();
    expect(await removePromotion(deps(), { apiKey: KEY_A_OPERATOR, promoId: kept })).toMatchObject({ ok: true, replanned: false });
  });
});
