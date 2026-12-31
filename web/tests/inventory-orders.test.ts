import { afterAll, beforeAll, describe, expect, inject, it } from "vitest";
import pg from "pg";
import { ORDER_ACTION_TEXT, ORDER_STATUS_TEXT, inboundText } from "@/lib/inventory/format";
import { MANUAL_STATUSES, ORDER_STATUSES, createOrderSchema, moveOrderSchema, receiptSchema, workbookRequestSchema } from "@/lib/inventory/input";
import { NEXT_STATUSES, OPEN_STATUSES, createOrder, createShortOrder,downloadWorkbook, editOrder, failureOf, loadOrders, moveOrder, recalculatePlan, receiveOrder, setExpectedDate, type OrderView } from "@/lib/inventory/orders";
import { runOrderExport, runPoExport } from "@/lib/inventory/export";
import { readCsv } from "./readback";
import { readPlan } from "@/lib/inventory/data";
import { draftSeen, orderSeen } from "@/lib/inventory/seen";
import { toView } from "@/lib/inventory/view";
import { createDb, pgDialect, withTenant, type Db } from "@/lib/server/db";
import { buildDatabase, type Built } from "./db-build";
import { KEY_A, KEY_A_OPERATOR, KEY_A_REVOKED, KEY_B, TENANT_A } from "./fixtures";

const adminDsn = inject("adminDsn");
const run = describe.skipIf(!adminDsn);

const RECEIPT_ONLY = ["partly_received", "received"];

describe("the order request schemas", () => {
  it("refuse a bad id, a move a person cannot make, a zero quantity and a tenant id nobody asked for", () => {
    const id = "11111111-1111-4111-8111-111111111111";
    expect(moveOrderSchema.safeParse({ apiKey: KEY_A_OPERATOR, orderId: id, to: "ordered", seen: "s" }).success).toBe(true);
    expect(moveOrderSchema.safeParse({ apiKey: KEY_A_OPERATOR, orderId: "nope", to: "ordered", seen: "s" }).success).toBe(false);
    for (const to of ["received", "partly_received", "draft", "bogus"]) expect(moveOrderSchema.safeParse({ apiKey: KEY_A_OPERATOR, orderId: id, to, seen: "s" }).success).toBe(false);
    expect([...MANUAL_STATUSES]).toEqual(["ordered", "confirmed", "shipped", "cancelled"]);
    const base = { apiKey: KEY_A_OPERATOR, orderId: id, lines: [{ lineId: 1, quantity: 5, received: 0 }] };
    expect(receiptSchema.safeParse(base).success).toBe(true);
    expect(receiptSchema.parse(base).allowOver).toBe(false);
    expect(receiptSchema.safeParse({ ...base, lines: [{ lineId: 1, quantity: 0, received: 0 }] }).success).toBe(false);
    expect(receiptSchema.safeParse({ ...base, lines: [{ lineId: 1, quantity: 1.5, received: 0 }] }).success).toBe(false);
    // a receipt says how many the screen showed, so it cannot be sent without that
    expect(receiptSchema.safeParse({ ...base, lines: [{ lineId: 1, quantity: 5 }] }).success).toBe(false);
    expect(receiptSchema.safeParse({ ...base, lines: [] }).success).toBe(false);
    expect(createOrderSchema.safeParse({ apiKey: KEY_A_OPERATOR, supplier: "  ", seen: "s" }).success).toBe(false);
    expect("tenantId" in createOrderSchema.parse({ apiKey: KEY_A_OPERATOR, supplier: "Acme Goods", seen: "s", tenantId: TENANT_A })).toBe(false);
  });

  it("bound the workbook settings the same way the backend does", () => {
    expect(workbookRequestSchema.safeParse({ apiKey: KEY_A }).success).toBe(true);
    // with both dates given, so a refused factor is refused for itself and not for a half entered promotion
    const dated = { promoFrom: "2026-12-01", promoTo: "2026-12-07" };
    expect(workbookRequestSchema.safeParse({ apiKey: KEY_A, ...dated, promoFactor: 20 }).success).toBe(true);
    for (const bad of [{ ...dated, promoFactor: 0 }, { ...dated, promoFactor: 21 }, { serviceLevel: 1 }, { serviceLevel: 0.4 }, { reviewDays: -1 }, { ...dated, promoFactor: 2, promoFrom: "tomorrow" }]) {
      expect(workbookRequestSchema.safeParse({ apiKey: KEY_A, ...bad }).success, JSON.stringify(bad)).toBe(false);
    }
  });
});

describe("the workbook promotion is all or nothing", () => {
  const ask = (over: object) => workbookRequestSchema.safeParse({ apiKey: KEY_A, ...over });
  const said = (over: object) => ask(over).error?.issues.map((i) => `${i.path.join(".")}: ${i.message}`);

  it("names what is missing rather than dropping what was given", () => {
    expect(said({ promoFrom: "2026-12-01", promoTo: "2026-12-07" })).toEqual(["promoFactor: Add a factor for the promotion, or leave all three empty."]);
    expect(said({ promoFactor: 1.5 })).toEqual(["promoFrom: Add a start date and an end date for the promotion, or leave all three empty."]);
    expect(said({ promoFactor: 1.5, promoFrom: "2026-12-07", promoTo: "2026-12-01" })).toEqual(["promoTo: The promotion cannot end before it starts"]);
    expect(ask({ promoFactor: 1.5, promoFrom: "2026-12-01", promoTo: "2026-12-01" }).success).toBe(true);
    expect(ask({}).success).toBe(true);
  });

  it("passes on the sentence the backend refuses a setting with", async () => {
    const refuse = (body: string) => (async () => new Response(body, { status: 422 })) as typeof fetch;
    const call = (body: string) => downloadWorkbook({ fetchImpl: refuse(body), apiBase: "http://b.test" }, { apiKey: KEY_A });
    expect(await call('{"detail": "The promotion cannot end before it starts."}')).toMatchObject({ code: "invalid_input", message: "The promotion cannot end before it starts." });
    expect(await call('{"detail": [{"loc": ["query"]}]}')).toMatchObject({ code: "invalid_input", message: "The workbook settings were not accepted." });
  });
});

describe("the words and the inbound text", () => {
  it("names every status and gives the buttons a person can press and no more", () => {
    expect(Object.keys(ORDER_STATUS_TEXT).sort()).toEqual([...ORDER_STATUSES].sort());
    expect(NEXT_STATUSES.ordered.map((s) => ORDER_ACTION_TEXT[s])).toEqual(["Mark confirmed", "Mark shipped", "Cancel order"]);
    expect(NEXT_STATUSES.draft.map((s) => ORDER_ACTION_TEXT[s])).toEqual(["Place order", "Cancel order"]);
    for (const s of ORDER_STATUSES) for (const next of NEXT_STATUSES[s]) expect(MANUAL_STATUSES as readonly string[]).toContain(next);
    expect(NEXT_STATUSES.shipped).not.toContain("cancelled");                              // goods in transit are not cancelled
    expect([NEXT_STATUSES.received, NEXT_STATUSES.cancelled]).toEqual([[], []]);
  });

  it("says what is inbound, from where, and when", () => {
    const base = { incoming: 0, inboundSource: "none" as const, inboundExpectedOn: null, inboundLate: false };
    expect(inboundText(base)).toBe("");
    expect(inboundText({ ...base, incoming: 45, inboundSource: "shopify" })).toBe("+45 inbound");
    expect(inboundText({ ...base, incoming: 60, inboundSource: "orders", inboundExpectedOn: "2026-12-01" })).toBe("+60 inbound, due 2026-12-01");
    expect(inboundText({ ...base, incoming: 60, inboundSource: "orders", inboundExpectedOn: "2026-11-20", inboundLate: true })).toBe("+60 inbound, was due 2026-11-20");
    expect(inboundText({ ...base, incoming: 60, inboundSource: "orders" })).toBe("+60 inbound");
  });

  it("turns a database refusal into a code and keeps the database's own words", () => {
    expect(failureOf(Object.assign(new Error("a purchase order cannot move from ordered to draft"), { code: "PO001" }))).toEqual({ ok: false, code: "conflict", message: "a purchase order cannot move from ordered to draft" });
    expect(failureOf(Object.assign(new Error("no such purchase order"), { code: "PO404" }))).toMatchObject({ code: "not_found" });
    expect(failureOf(Object.assign(new Error("a received quantity must be above zero"), { code: "PO006" }))).toMatchObject({ code: "invalid_input" });
    expect(failureOf(Object.assign(new Error("connection string with secret"), { code: "08006" }))).toEqual({ ok: false, code: "failed", message: "The request failed. Try again." });
    expect(failureOf(new Error("boom"))).toMatchObject({ code: "failed" });
  });
});

describe("the workbook download", () => {
  const bytes = Buffer.from("PK-fake-xlsx-bytes");

  function stub(status: number, seen: { url?: string; auth?: string | null }) {
    return (async (url: string | URL | Request, init?: RequestInit) => {
      seen.url = String(url);
      seen.auth = new Headers(init?.headers).get("Authorization");
      return new Response(status === 200 ? bytes : "x", { status, headers: status === 200 ? { "content-disposition": 'attachment; filename="inventory-plan-2026-11-24.xlsx"' } : {} });
    }) as typeof fetch;
  }

  it("asks the backend with the key as a bearer token and no tenant, and hands the bytes on", async () => {
    const seen: { url?: string; auth?: string | null } = {};
    const r = await downloadWorkbook({ fetchImpl: stub(200, seen), apiBase: "http://backend.test/" }, { apiKey: KEY_A, promoFactor: 1.5, promoFrom: "2026-12-01", promoTo: "2026-12-07" });
    expect(r).toEqual({
      ok: true,
      filename: "inventory-plan-2026-11-24.xlsx",
      mimeType: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
      base64: bytes.toString("base64"),
    });
    expect(seen.url).toBe("http://backend.test/api/inventory/workbook?promo_factor=1.5&promo_from=2026-12-01&promo_to=2026-12-07");
    expect(seen.auth).toBe(`Bearer ${KEY_A}`);
    expect(seen.url).not.toMatch(/tenant/i);
    const plain: { url?: string } = {};
    await downloadWorkbook({ fetchImpl: stub(200, plain), apiBase: "http://backend.test" }, { apiKey: KEY_A });
    expect(plain.url).toBe("http://backend.test/api/inventory/workbook");
  });

  it("meets each refusal of the backend with its own message and never sends a bad request", async () => {
    const call = (status: number) => downloadWorkbook({ fetchImpl: stub(status, {}), apiBase: "http://b.test" }, { apiKey: KEY_A });
    expect(await call(401)).toMatchObject({ ok: false, code: "unauthorized" });
    expect(await call(403)).toMatchObject({ ok: false, code: "forbidden" });
    expect(await call(404)).toMatchObject({ ok: false, code: "no_data" });
    expect(await call(422)).toMatchObject({ ok: false, code: "invalid_input" });
    expect(await call(500)).toMatchObject({ ok: false, code: "failed" });
    const down = (async () => {
      throw new Error("ECONNREFUSED http://secret-host");
    }) as typeof fetch;
    const r = await downloadWorkbook({ fetchImpl: down, apiBase: "http://b.test" }, { apiKey: KEY_A });
    expect(r).toMatchObject({ ok: false, code: "failed" });
    expect(JSON.stringify(r)).not.toContain("secret-host");
    let sent = false;
    const spy = (async () => {
      sent = true;
      return new Response("x");
    }) as typeof fetch;
    expect(await downloadWorkbook({ fetchImpl: spy }, { apiKey: KEY_A, promoFactor: 0, promoFrom: "2026-12-01", promoTo: "2026-12-07" })).toMatchObject({ ok: false, code: "invalid_input" });
    expect(sent).toBe(false);
  });
});

run("purchase orders against Postgres, as the request role", () => {
  let db: Db;
  let admin: pg.Client;
  const deps = (today = "2026-11-24") => ({ db, today: () => today });

  // what a page that has just read the order, or the plan, sends with a press
  const seenOf = async (orderId: string) => {
    const read = await loadOrders(deps(), { apiKey: KEY_A });
    const found = read.ok ? read.orders.find((o) => o.id === orderId) : undefined;
    return found ? orderSeen(found) : "not listed";
  };
  const draftOf = async (supplier: string) => {
    const found = toView(await withTenant(db, TENANT_A, (trx) => readPlan(trx))).orders.find((o) => o.supplier === supplier);
    return found ? draftSeen(found) : "not on the plan";
  };
  const make = async (req: { apiKey: string; supplier: string }) => createOrder(deps(), { ...req, seen: await draftOf(req.supplier) });
  const move = async (req: { apiKey: string; orderId: string; to: string; on?: string }) => moveOrder(deps(), { ...req, seen: await seenOf(req.orderId) });
  const setDate = async (req: { apiKey: string; orderId: string; expectedOn: string }) => setExpectedDate(deps(), { ...req, seen: await seenOf(req.orderId) });

  let built: Built;

  // a database of its own: orders placed here change what the plan has left to order, which the other files read
  beforeAll(async () => {
    built = await buildDatabase("analytics_web_orders_test", { loginRole: false });
    db = createDb(pgDialect(built.adminDsn, 4));
    admin = new pg.Client({ connectionString: built.adminDsn });
    await admin.connect();
  });

  afterAll(async () => {
    await admin.end();
    await db.destroy();
  });

  it("the buttons drawn are the database's transition table less the two moves only a receipt makes", async () => {
    const rows = (await admin.query("select from_status, to_status from inventory_po_transition")).rows as { from_status: string; to_status: string }[];
    expect(rows).toHaveLength(15);
    for (const status of ORDER_STATUSES) {
      const legal = rows.filter((r) => r.from_status === status && !RECEIPT_ONLY.includes(r.to_status)).map((r) => r.to_status);
      expect([...NEXT_STATUSES[status]].sort(), status).toEqual(legal.sort());
    }
    expect([...OPEN_STATUSES].sort()).toEqual(["confirmed", "ordered", "partly_received", "shipped"]);
  });

  it("makes a draft from the plan, places it with the date the lead time gives, receives it in two parts and finishes it", async () => {
    const made = await make({ apiKey: KEY_A_OPERATOR, supplier: "Acme Goods" });
    expect(made.ok).toBe(true);
    if (!made.ok) return;
    const draft = made.orders.find((o) => o.supplier === "Acme Goods" && o.status === "draft") as OrderView;
    expect(draft).toMatchObject({ currency: "USD", planAsOf: "2026-11-24", orderedOn: null, expectedOn: null, openUnits: 60, total: "$480.00", linesWithoutCost: 0, late: false, canReceive: false });
    expect(draft.lines.map((l) => [l.sku, l.description, l.ordered, l.received, l.unitCost])).toEqual([["TEE-1", "Studio Tee", 60, 0, "$8.00"]]);
    expect(draft.nextStatuses).toEqual(["ordered", "cancelled"]);

    const openNow = await loadOrders(deps(), { apiKey: KEY_A, status: "open" });
    expect(openNow.ok && openNow.orders.some((o) => o.id === draft.id)).toBe(false); // a draft is not placed, so it is not an open order

    const again = await make({ apiKey: KEY_A_OPERATOR, supplier: "Acme Goods" });
    expect(again).toMatchObject({ ok: false, code: "conflict" });
    expect(again.ok === false && again.message).toContain("already open");

    const placed = await move({ apiKey: KEY_A_OPERATOR, orderId: draft.id, to: "ordered", on: "2026-11-24" });
    const order = (placed.ok ? placed.orders.find((o) => o.id === draft.id) : undefined) as OrderView;
    expect(order).toMatchObject({ status: "ordered", orderedOn: "2026-11-24", expectedOn: "2026-12-03", leadTimeDays: 9, canReceive: true });
    expect(order.nextStatuses).toEqual(["confirmed", "shipped", "cancelled"]);

    const late = await loadOrders(deps("2026-12-04"), { apiKey: KEY_A, status: "open" });
    expect(late.ok && late.orders.find((o) => o.id === draft.id)?.late).toBe(true);
    const notYet = await loadOrders(deps("2026-12-03"), { apiKey: KEY_A, status: "open" });
    expect(notYet.ok && notYet.orders.find((o) => o.id === draft.id)?.late).toBe(false);

    const moved = await setDate({ apiKey: KEY_A_OPERATOR, orderId: draft.id, expectedOn: "2026-12-10" });
    expect(moved.ok && moved.orders.find((o) => o.id === draft.id)?.expectedOn).toBe("2026-12-10");

    const lineId = order.lines[0]?.id as number;
    const part = await receiveOrder(deps(), { apiKey: KEY_A_OPERATOR, orderId: draft.id, lines: [{ lineId, quantity: 25, received: 0 }] });
    expect(part.ok && part.orders.find((o) => o.id === draft.id)).toMatchObject({ status: "partly_received", openUnits: 35, nextStatuses: ["cancelled"] });

    const over = await receiveOrder(deps(), { apiKey: KEY_A_OPERATOR, orderId: draft.id, lines: [{ lineId, quantity: 36, received: 25 }] });
    expect(over).toMatchObject({ ok: false, code: "conflict" });
    expect(over.ok === false && over.message).toContain("more than was ordered");
    const unchanged = await loadOrders(deps(), { apiKey: KEY_A, status: "partly_received" });
    expect(unchanged.ok && unchanged.orders.find((o) => o.id === draft.id)?.lines[0]?.received).toBe(25);

    const done = await receiveOrder(deps(), { apiKey: KEY_A_OPERATOR, orderId: draft.id, lines: [{ lineId, quantity: 38, received: 25 }], allowOver: true });
    const finished = (done.ok ? done.orders.find((o) => o.id === draft.id) : undefined) as OrderView;
    expect(finished).toMatchObject({ status: "received", openUnits: 0, canReceive: false, nextStatuses: [], closedOn: expect.stringMatching(/^\d{4}-\d{2}-\d{2}$/) });
    expect(finished.lines[0]).toMatchObject({ received: 63, open: 0, overReceived: true });
    expect(await receiveOrder(deps(), { apiKey: KEY_A_OPERATOR, orderId: draft.id, lines: [{ lineId, quantity: 1, received: 63 }], allowOver: true })).toMatchObject({ ok: false, code: "conflict" });
  });

  it("refuses an illegal move and a move a person cannot make, and cancelling frees the supplier for a new draft", async () => {
    const made = await make({ apiKey: KEY_A_OPERATOR, supplier: "Borealis Textiles" });
    expect(made.ok).toBe(true);
    if (!made.ok) return;
    const draft = made.orders.find((o) => o.supplier === "Borealis Textiles" && o.status === "draft") as OrderView;
    expect(draft.total).toBeNull();                                                      // no unit cost on its line: no total is invented
    expect(draft.linesWithoutCost).toBe(1);
    for (const to of ["shipped", "confirmed"] as const) {
      const r = await move({ apiKey: KEY_A_OPERATOR, orderId: draft.id, to });
      expect(r, to).toMatchObject({ ok: false, code: "conflict" });                       // a draft is placed first
    }
    expect(await move({ apiKey: KEY_A_OPERATOR, orderId: draft.id, to: "received" })).toMatchObject({ ok: false, code: "invalid_input" });
    const cancelled = await move({ apiKey: KEY_A_OPERATOR, orderId: draft.id, to: "cancelled" });
    expect(cancelled.ok && cancelled.orders.find((o) => o.id === draft.id)).toMatchObject({ status: "cancelled", nextStatuses: [] });
    expect(await move({ apiKey: KEY_A_OPERATOR, orderId: draft.id, to: "ordered" })).toMatchObject({ ok: false, code: "conflict" });
    const next = await make({ apiKey: KEY_A_OPERATOR, supplier: "Borealis Textiles" });
    expect(next.ok && next.orders.filter((o) => o.supplier === "Borealis Textiles" && o.status === "draft")).toHaveLength(1);
  });

  it("a viewer key reads and is refused every change with its reason, a revoked key is unauthorised, and a supplier with nothing to order says so", async () => {
    expect((await loadOrders(deps(), { apiKey: KEY_A })).ok).toBe(true);
    const id = "22222222-2222-4222-8222-222222222222";
    for (const r of [
      await make({ apiKey: KEY_A, supplier: "Acme Goods" }),
      await move({ apiKey: KEY_A, orderId: id, to: "ordered" }),
      await setDate({ apiKey: KEY_A, orderId: id, expectedOn: "2026-12-01" }),
      await receiveOrder(deps(), { apiKey: KEY_A, orderId: id, lines: [{ lineId: 1, quantity: 1, received: 0 }] }),
    ]) {
      expect(r).toMatchObject({ ok: false, code: "forbidden", message: "A viewer key cannot change a purchase order." });
    }
    expect(await loadOrders(deps(), { apiKey: KEY_A_REVOKED })).toMatchObject({ ok: false, code: "unauthorized" });
    expect(await make({ apiKey: KEY_A_OPERATOR, supplier: "Nobody Ltd" })).toMatchObject({ ok: false, code: "not_found" });
    expect(await make({ apiKey: KEY_B, supplier: "Acme Goods" })).toMatchObject({ ok: false, code: "not_found" });     // tenant B has no such supplier
  });

  it("another tenant's order cannot be read, moved or received, and answers as an order that is not there", async () => {
    // the plan has run again since the first test ordered what it suggested
    await admin.query("update inventory_plan_run set created_at = clock_timestamp()");
    const ordered = await make({ apiKey: KEY_A_OPERATOR, supplier: "Acme Goods" });
    expect(ordered.ok).toBe(true);
    if (!ordered.ok) return;
    const draft = ordered.orders.find((o) => o.supplier === "Acme Goods" && o.status === "draft") as OrderView;
    const theirs = await loadOrders(deps(), { apiKey: KEY_B });
    expect(theirs).toEqual({ ok: true, orders: [] });
    const missing = "33333333-3333-4333-8333-333333333333";
    const a = await move({ apiKey: KEY_B, orderId: draft.id, to: "cancelled" });
    const b = await move({ apiKey: KEY_B, orderId: missing, to: "cancelled" });
    expect(a).toMatchObject({ ok: false, code: "not_found" });
    expect(a).toEqual(b);
    expect(await receiveOrder(deps(), { apiKey: KEY_B, orderId: draft.id, lines: [{ lineId: draft.lines[0]?.id ?? 1, quantity: 1, received: 0 }] })).toMatchObject({ ok: false, code: "not_found" });
    expect(await withTenant(db, TENANT_A, async (trx) => (await trx.selectFrom("inventory_purchase_order").select("status").where("id", "=", draft.id).executeTakeFirst())?.status)).toBe("draft");
    await move({ apiKey: KEY_A_OPERATOR, orderId: draft.id, to: "cancelled" });
  });

  it("what was ordered since the plan ran is taken off what the plan suggests, and a receipt from an old screen is refused", async () => {
    const tee = async () => (await withTenant(db, TENANT_A, (trx) => readPlan(trx))).lines.find((l) => l.sku === "TEE-1");
    // the plan is taken to be newer than every order made above, then one order is placed after it
    await admin.query("update inventory_plan_run set created_at = clock_timestamp()");
    expect(await tee()).toMatchObject({ suggestedQty: 60, orderedSince: 0 });
    const made = await make({ apiKey: KEY_A_OPERATOR, supplier: "Acme Goods" });
    const draft = (made.ok ? made.orders.find((o) => o.supplier === "Acme Goods" && o.status === "draft") : undefined) as OrderView;
    expect(await tee()).toMatchObject({ suggestedQty: 60, orderedSince: 0 }); // a draft is not on its way
    const placed = await move({ apiKey: KEY_A_OPERATOR, orderId: draft.id, to: "ordered" });
    expect(placed.ok).toBe(true);
    expect(await tee()).toMatchObject({ suggestedQty: 0, orderedSince: 60 });
    const again = await make({ apiKey: KEY_A_OPERATOR, supplier: "Acme Goods" });
    expect(again).toMatchObject({ ok: false, code: "conflict" });
    expect(again.ok === false && again.message).toContain("already ordered");

    const lineId = draft.lines[0]?.id as number;
    const first = await receiveOrder(deps(), { apiKey: KEY_A_OPERATOR, orderId: draft.id, lines: [{ lineId, quantity: 20, received: 0 }] });
    expect(first.ok).toBe(true);
    // somebody whose screen still shows nothing received records the same delivery
    const second = await receiveOrder(deps(), { apiKey: KEY_A_OPERATOR, orderId: draft.id, lines: [{ lineId, quantity: 20, received: 0 }] });
    expect(second).toMatchObject({ ok: false, code: "stale" });
    const after = await loadOrders(deps(), { apiKey: KEY_A, status: "partly_received" });
    expect(after.ok && after.orders.find((o) => o.id === draft.id)?.lines[0]?.received).toBe(20);
    // what came in is said as received, and only the rest is still on order
    expect(await tee()).toMatchObject({ orderedSince: 60, receivedSince: 20, openSince: 40 });

    // the order can still be handed to its supplier: as a file, with the quantities as ordered
    const file = await runOrderExport({ db }, { apiKey: KEY_A, orderId: draft.id, format: "csv" });
    expect(file.ok && file.filename).toMatch(/^purchase-order-\d{4}-\d{2}-\d{2}-acme-goods-PO-[0-9A-F]{8}\.csv$/);
    const rows = readCsv(Buffer.from(file.ok ? file.base64 : "", "base64"));
    expect(rows[1]).toEqual(["Acme Goods", expect.stringMatching(/^\d{4}-\d{2}-\d{2}$/), "TEE-1", "Studio Tee", "60", "8.00", "480.00", "USD", "PO-" + draft.id.slice(0, 8).toUpperCase()]);
    // the files name the order by the number on its card
    expect(rows[0]?.at(-1)).toBe("order_number");
    // another account's order is not there
    expect(await runOrderExport({ db }, { apiKey: KEY_B, orderId: draft.id, format: "csv" })).toMatchObject({ ok: false, code: "no_data" });
  });

  it("changes a draft's quantities and takes a line off, each written down, and touches no other order", async () => {
    const list = async () => {
      const r = await loadOrders(deps(), { apiKey: KEY_A });
      return r.ok ? r.orders : [];
    };
    for (const o of (await list()).filter((o) => o.status === "draft")) await move({ apiKey: KEY_A_OPERATOR, orderId: o.id, to: "cancelled" });
    const made = await make({ apiKey: KEY_A_OPERATOR, supplier: "Borealis Textiles" });
    const draft = (made.ok ? made.orders.find((o) => o.status === "draft") : undefined) as OrderView;
    await admin.query("insert into inventory_purchase_order_line (tenant_id, order_id, description, quantity_ordered) values ($1, $2, 'Extra line', 5)", [TENANT_A, draft.id]);
    const lines = async () => ((await list()).find((o) => o.id === draft.id) as OrderView).lines;
    const first = (await lines()).find((l) => l.description !== "Extra line") as OrderView["lines"][number];
    const extra = (await lines()).find((l) => l.description === "Extra line") as OrderView["lines"][number];
    const change = (changes: { lineId: number; quantity: number; seen: number }[], apiKey = KEY_A_OPERATOR) => editOrder(deps(), { apiKey, orderId: draft.id, lines: changes });

    expect(await change([{ lineId: first.id, quantity: 250, seen: first.ordered }], KEY_A)).toMatchObject({ ok: false, code: "forbidden" });
    expect(await change([{ lineId: first.id, quantity: 250, seen: first.ordered }], KEY_B)).toMatchObject({ ok: false, code: "not_found" });
    expect(await change([{ lineId: first.id, quantity: 250, seen: first.ordered + 1 }])).toMatchObject({ ok: false, code: "stale" });
    expect(await change([{ lineId: first.id, quantity: 250, seen: first.ordered }])).toMatchObject({ ok: true });
    expect((await lines()).find((l) => l.id === first.id)?.ordered).toBe(250);
    // the files made from the plan hold the saved draft's quantity and number, not what the plan suggested
    for (const supplier of ["Borealis Textiles", undefined]) {
      const file = await runPoExport({ db }, { apiKey: KEY_A, format: "csv", ...(supplier ? { supplier } : {}) });
      const rows = readCsv(Buffer.from(file.ok ? file.base64 : "", "base64"));
      const own = rows.filter((r) => r[0] === "Borealis Textiles");
      expect(own.map((r) => [r[3], r[4]])).toContainEqual([first.description, "250"]);
      expect(own.map((r) => r.at(-1))).toContain("PO-" + draft.id.slice(0, 8).toUpperCase());
      expect(rows[0]?.at(-1)).toBe("order_number");
      // one supplier's file of a saved draft is named by that order
      if (supplier) expect(file.ok && file.filename).toContain("-PO-" + draft.id.slice(0, 8).toUpperCase() + ".csv");
    }
    expect(await change([{ lineId: extra.id, quantity: 0, seen: 5 }])).toMatchObject({ ok: true });
    expect((await lines()).map((l) => l.id)).toEqual([first.id]);
    // the last line stays: an order with nothing on it is cancelled instead
    expect(await change([{ lineId: first.id, quantity: 0, seen: 250 }])).toMatchObject({ ok: false, code: "conflict", message: "an order keeps at least one line: cancel the order instead" });
    const events = (await admin.query("select detail from inventory_po_event where order_id = $1 and kind = 'line' order by id", [draft.id])).rows;
    expect(events.map((e) => [e.detail.from, e.detail.to])).toEqual([[first.ordered, 250], [5, 0]]);
    // a placed order's quantities are what was sent to the supplier
    await move({ apiKey: KEY_A_OPERATOR, orderId: draft.id, to: "ordered" });
    expect(await change([{ lineId: first.id, quantity: 9, seen: 250 }])).toMatchObject({ ok: false, code: "conflict", message: "only a draft order can be changed, this one is ordered" });
  });

  it("gives a shortage row the date its order is expected now, and keeps the plan's beside it", async () => {
    // the plan has run again since the orders above were placed, so the supplier can be ordered from
    await admin.query("update inventory_plan_run set created_at = clock_timestamp()");
    const made = await make({ apiKey: KEY_A_OPERATOR, supplier: "Borealis Textiles" });
    const draft = (made.ok ? made.orders.find((o) => o.supplier === "Borealis Textiles" && o.status === "draft") : undefined) as OrderView;
    await move({ apiKey: KEY_A_OPERATOR, orderId: draft.id, to: "ordered" });
    await setDate({ apiKey: KEY_A_OPERATOR, orderId: draft.id, expectedOn: "2027-01-11" });
    const variant = (await admin.query("select variant_id::text as id from inventory_purchase_order_line where order_id = $1 and variant_id is not null limit 1", [draft.id])).rows[0].id as string;
    // the plan run after that order was placed, counting it as inbound with the date it then had
    await admin.query("update inventory_plan_run set created_at = clock_timestamp()");
    await admin.query("update inventory_plan_line set inbound_source = 'orders', inbound_expected_on = '2026-12-01', inbound_late = true where variant_id = $1::uuid", [variant]);
    try {
      const plan = await withTenant(db, TENANT_A, (trx) => readPlan(trx));
      expect(plan.lines.find((l) => l.variantId === variant)).toMatchObject({ inboundExpectedOn: "2027-01-11", inboundWas: "2026-12-01", inboundLate: false });
    } finally {
      await admin.query("update inventory_plan_line set inbound_source = 'none', inbound_expected_on = null, inbound_late = false where variant_id = $1::uuid", [variant]);
      await move({ apiKey: KEY_A_OPERATOR, orderId: draft.id, to: "cancelled" });
    }
  });

  it("says how much of what the plan counted as on the way was on an order cancelled since", async () => {
    // only the order made here is on the way
    for (const { id } of (await admin.query("select id from inventory_purchase_order where supplier_name = 'Borealis Textiles' and status in ('ordered', 'confirmed', 'shipped')")).rows) {
      await move({ apiKey: KEY_A_OPERATOR, orderId: id as string, to: "cancelled" });
    }
    await admin.query("update inventory_plan_run set created_at = clock_timestamp()");
    const made = await make({ apiKey: KEY_A_OPERATOR, supplier: "Borealis Textiles" });
    const draft = (made.ok ? made.orders.find((o) => o.supplier === "Borealis Textiles" && o.status === "draft") : undefined) as OrderView;
    await move({ apiKey: KEY_A_OPERATOR, orderId: draft.id, to: "ordered" });
    const first = (await admin.query("select variant_id::text as id, quantity_ordered as units from inventory_purchase_order_line where order_id = $1 and variant_id is not null limit 1", [draft.id])).rows[0] as { id: string; units: number };
    const planned = (await admin.query("select incoming, inbound_source from inventory_plan_line where variant_id = $1::uuid", [first.id])).rows[0] as { incoming: number; inbound_source: string };
    // the plan run after that order was placed, counting it as inbound
    await admin.query("update inventory_plan_run set created_at = clock_timestamp()");
    await admin.query("update inventory_plan_line set inbound_source = 'orders', incoming = $2 where variant_id = $1::uuid", [first.id, first.units]);
    try {
      const read = async () => (await withTenant(db, TENANT_A, (trx) => readPlan(trx))).lines.find((l) => l.variantId === first.id);
      expect((await read())?.inboundCancelled).toBeUndefined();
      await move({ apiKey: KEY_A_OPERATOR, orderId: draft.id, to: "cancelled" });
      expect(await read()).toMatchObject({ incoming: 0, inboundCancelled: first.units });
      // once the plan has run again the cancelled order is nothing to it
      await admin.query("update inventory_plan_run set created_at = clock_timestamp()");
      expect((await read())?.inboundCancelled).toBeUndefined();
    } finally {
      await admin.query("update inventory_plan_line set inbound_source = $2, incoming = $3 where variant_id = $1::uuid", [first.id, planned.inbound_source, planned.incoming]);
    }
  });

  it("takes what has arrived, or was cancelled, off what the plan counted as on the way", async () => {
    // only the orders made here are on the way
    for (const { id } of (await admin.query("select id from inventory_purchase_order where supplier_name = 'Borealis Textiles' and status in ('ordered', 'confirmed', 'shipped')")).rows) {
      await move({ apiKey: KEY_A_OPERATOR, orderId: id as string, to: "cancelled" });
    }
    for (const end of ["received", "cancelled"] as const) {
      // the plan has run again, so the supplier can be ordered from
      await admin.query("update inventory_plan_run set created_at = clock_timestamp()");
      const made = await make({ apiKey: KEY_A_OPERATOR, supplier: "Borealis Textiles" });
      const draft = (made.ok ? made.orders.find((o) => o.supplier === "Borealis Textiles" && o.status === "draft") : undefined) as OrderView;
      await move({ apiKey: KEY_A_OPERATOR, orderId: draft.id, to: "ordered" });
      const units = draft.lines.reduce((sum, l) => sum + l.ordered, 0);
      const variant = (await admin.query("select variant_id::text as id from inventory_purchase_order_line where order_id = $1 and variant_id is not null limit 1", [draft.id])).rows[0].id as string;
      // the plan run after that order was placed, and counted it as inbound
      await admin.query("update inventory_plan_run set created_at = clock_timestamp()");
      await admin.query("update inventory_plan_line set inbound_source = 'orders', incoming = $2, inbound_expected_on = '2026-12-01' where variant_id = $1::uuid", [variant, units]);
      const read = async () => (await withTenant(db, TENANT_A, (trx) => readPlan(trx))).lines.find((l) => l.variantId === variant);
      try {
        expect((await read())?.incoming, end).toBe(units);
        if (end === "received") await receiveOrder(deps(), { apiKey: KEY_A_OPERATOR, orderId: draft.id, lines: draft.lines.map((l) => ({ lineId: l.id, quantity: l.ordered, received: 0 })) });
        else await move({ apiKey: KEY_A_OPERATOR, orderId: draft.id, to: "cancelled" });
        expect(await read(), end).toMatchObject({ incoming: 0, inboundExpectedOn: null, inboundLate: false });
      } finally {
        await admin.query("update inventory_plan_line set inbound_source = 'none', incoming = 0, inbound_expected_on = null where variant_id = $1::uuid", [variant]);
      }
      if (end !== "cancelled") continue;
      // its file is a record that cannot be taken for one to send
      const file = await runOrderExport({ db }, { apiKey: KEY_A, orderId: draft.id, format: "csv" });
      expect(file.ok && file.filename).toContain(`-PO-${draft.id.slice(0, 8).toUpperCase()}-cancelled.csv`);
      const rows = readCsv(Buffer.from(file.ok ? file.base64 : "", "base64"));
      expect(rows[0]?.at(-1)).toBe("status");
      expect(rows[1]?.at(-1)).toBe(`CANCELLED, do not supply (0 of ${draft.lines[0]?.ordered} received)`);
      expect(rows[1]?.[1]).toBe("");
    }
  });

  it("refuses a press made on a page that is out of date, and changes nothing", async () => {
    for (const o of ((await loadOrders(deps(), { apiKey: KEY_A })) as { orders: OrderView[] }).orders) {
      if (o.supplier === "Borealis Textiles" && ["draft", "ordered", "confirmed"].includes(o.status)) await move({ apiKey: KEY_A_OPERATOR, orderId: o.id, to: "cancelled" });
    }
    await admin.query("update inventory_plan_run set created_at = clock_timestamp()");
    const shownDraft = await draftOf("Borealis Textiles");
    // the plan is worked out again while the page stays open
    const units = (await admin.query("select id, suggested_qty from inventory_plan_line where supplier_name = 'Borealis Textiles' and needs_reorder and suggested_qty > 0 limit 1")).rows[0];
    await admin.query("update inventory_plan_line set suggested_qty = $2 where id = $1", [units.id, units.suggested_qty + 12]);
    const changed = { ok: false, code: "stale", message: "This changed since the page was read, so nothing was done. Look at it, then press again." };
    try {
      expect(await createOrder(deps(), { apiKey: KEY_A_OPERATOR, supplier: "Borealis Textiles", seen: shownDraft })).toMatchObject(changed);
    } finally {
      await admin.query("update inventory_plan_line set suggested_qty = $2 where id = $1", [units.id, units.suggested_qty]);
    }
    const made = await make({ apiKey: KEY_A_OPERATOR, supplier: "Borealis Textiles" });
    const draft = (made.ok ? made.orders.find((o) => o.supplier === "Borealis Textiles" && o.status === "draft") : undefined) as OrderView;
    const status = async () => (await admin.query("select status, to_char(expected_on, 'YYYY-MM-DD') as due from inventory_purchase_order where id = $1", [draft.id])).rows[0];
    const press = (to: string, shown: OrderView) => moveOrder(deps(), { apiKey: KEY_A_OPERATOR, orderId: draft.id, to, seen: orderSeen(shown) });

    // another tab saves a new quantity: the old page places nothing
    const first = draft.lines[0];
    await editOrder(deps(), { apiKey: KEY_A_OPERATOR, orderId: draft.id, lines: [{ lineId: first.id, quantity: first.ordered + 1, seen: first.ordered }] });
    expect(await press("ordered", draft)).toMatchObject(changed);
    expect(await status()).toMatchObject({ status: "draft" });

    // another tab places it: the page still showing a draft cancels nothing
    const now = ((await loadOrders(deps(), { apiKey: KEY_A })) as { orders: OrderView[] }).orders.find((o) => o.id === draft.id) as OrderView;
    expect(await press("ordered", now)).toMatchObject({ ok: true });
    expect(await press("cancelled", now)).toMatchObject(changed);
    expect(await status()).toMatchObject({ status: "ordered" });

    // another tab changes the date: the old page's date does not overwrite it
    const placed = ((await loadOrders(deps(), { apiKey: KEY_A })) as { orders: OrderView[] }).orders.find((o) => o.id === draft.id) as OrderView;
    await setDate({ apiKey: KEY_A_OPERATOR, orderId: draft.id, expectedOn: "2027-03-01" });
    expect(await setExpectedDate(deps(), { apiKey: KEY_A_OPERATOR, orderId: draft.id, expectedOn: "2027-04-01", seen: orderSeen(placed) })).toMatchObject(changed);
    expect(await status()).toMatchObject({ due: "2027-03-01" });

    // a date before the order was placed is refused with its reason, on its box
    expect(await setDate({ apiKey: KEY_A_OPERATOR, orderId: draft.id, expectedOn: "2025-01-29" })).toMatchObject({
      ok: false,
      code: "invalid_input",
      message: "The expected date cannot be before the order date.",
      fieldErrors: { expectedOn: ["The expected date cannot be before the order date."] },
    });
    await move({ apiKey: KEY_A_OPERATOR, orderId: draft.id, to: "cancelled" });
  });

  it("asks the backend to work the plan out again, with the key and no tenant, and says why it could not", async () => {
    let seen = "";
    const answer = (status: number, body: object) =>
      (async (url: string | URL | Request, init?: RequestInit) => {
        seen = `${init?.method} ${String(url)} ${new Headers(init?.headers).get("authorization")}`;
        return new Response(JSON.stringify(body), { status });
      }) as typeof fetch;
    const call = (status: number, body: object = {}) => recalculatePlan({ fetchImpl: answer(status, body), apiBase: "http://b.test" }, { apiKey: KEY_A_OPERATOR });
    expect(await call(200, { as_of: "2026-12-30", variants: 4 })).toEqual({ ok: true, asOf: "2026-12-30" });
    expect(seen).toBe(`POST http://b.test/api/inventory/plan Bearer ${KEY_A_OPERATOR}`);
    expect(await call(401)).toMatchObject({ ok: false, code: "unauthorized" });
    expect(await call(403)).toMatchObject({ ok: false, code: "forbidden" });
    expect(await call(404)).toMatchObject({ ok: false, code: "not_found" });
    expect(await call(500)).toMatchObject({ ok: false, code: "failed" });
    expect(await call(200, {})).toMatchObject({ ok: false, code: "failed" });
  });

  it("the stored plan carries where the inbound figure came from", async () => {
    const plan = await withTenant(db, TENANT_A, (trx) => readPlan(trx));
    expect(plan.lines.every((l) => l.inboundSource === "none" && l.inboundExpectedOn === null && l.inboundLate === false)).toBe(true);
    await admin.query("update inventory_plan_line set inbound_source = 'orders', inbound_expected_on = '2026-12-01', inbound_late = true, incoming = 60 where sku = 'CAP-R' and tenant_id = $1", [TENANT_A]);
    try {
      const after = await withTenant(db, TENANT_A, (trx) => readPlan(trx));
      expect(after.lines.find((l) => l.sku === "CAP-R")).toMatchObject({ inboundSource: "orders", inboundExpectedOn: "2026-12-01", inboundLate: true, incoming: 60 });
    } finally {
      await admin.query("update inventory_plan_line set inbound_source = 'none', inbound_expected_on = null, inbound_late = false, incoming = 0 where sku = 'CAP-R' and tenant_id = $1", [TENANT_A]);
    }
  });

  it("offers no minimum order by itself for the few units an open order left out, and makes one when a person asks (migrations/072)", async () => {
    const all = async () => {
      const r = await loadOrders(deps(), { apiKey: KEY_A });
      return r.ok ? r.orders : [];
    };
    const view = async () => toView(await withTenant(db, TENANT_A, (trx) => readPlan(trx)));
    for (const o of (await all()).filter((o) => o.status === "draft")) await move({ apiKey: KEY_A_OPERATOR, orderId: o.id, to: "cancelled" });
    await admin.query("update inventory_plan_run set created_at = clock_timestamp()");
    await admin.query("update inventory_plan_line set suggested_qty = 204 where sku = 'TEE-1' and tenant_id = $1", [TENANT_A]);
    await admin.query("update inventory_variant set moq = 60, pack_size = 12 where sku = 'TEE-1' and tenant_id = $1", [TENANT_A]);
    const made = await make({ apiKey: KEY_A_OPERATOR, supplier: "Acme Goods" });
    const draft = (made.ok ? made.orders.find((o) => o.supplier === "Acme Goods" && o.status === "draft") : undefined) as OrderView;
    await editOrder(deps(), { apiKey: KEY_A_OPERATOR, orderId: draft.id, lines: [{ lineId: draft.lines[0]?.id as number, quantity: 200, seen: 204 }] });
    expect(await move({ apiKey: KEY_A_OPERATOR, orderId: draft.id, to: "ordered" })).toMatchObject({ ok: true });

    const plan = await view();
    const tee = plan.lines.find((l) => l.sku === "TEE-1") as (typeof plan.lines)[number];
    expect(tee).toMatchObject({ suggestedQty: 0, orderedSince: 200, slightlyShort: { by: 4, smallest: 60 } });
    expect(plan.orders.find((o) => o.supplier === "Acme Goods")).toBeUndefined();

    const ask = (quantity: number, apiKey = KEY_A_OPERATOR) => createShortOrder(deps(), { apiKey, variantId: tee.variantId, quantity });
    expect(await ask(60, KEY_A)).toMatchObject({ ok: false, code: "forbidden" });
    expect(await ask(48)).toMatchObject({ ok: false, code: "stale" });
    const asked = await ask(60);
    const short = (asked.ok ? asked.orders.find((o) => o.supplier === "Acme Goods" && o.status === "draft") : undefined) as OrderView;
    expect(short).toMatchObject({ total: "$480.00", openUnits: 60, currency: "USD" });
    expect(short.lines.map((l) => [l.sku, l.ordered])).toEqual([["TEE-1", 60]]);
    expect(await ask(60)).toMatchObject({ ok: false, code: "conflict" });
    await move({ apiKey: KEY_A_OPERATOR, orderId: short.id, to: "cancelled" });
    await move({ apiKey: KEY_A_OPERATOR, orderId: draft.id, to: "cancelled" });
  });

  // last: it empties the plan
  it("says why a plan with no variants is empty: the store is disconnected, or none is connected", async () => {
    const why = async () => (await withTenant(db, TENANT_A, (trx) => readPlan(trx))).noStore;
    await admin.query("delete from inventory_plan_line where tenant_id = $1", [TENANT_A]);
    await admin.query("delete from platform_connection where tenant_id = $1 and platform = 'shopify'", [TENANT_A]);
    expect(await why()).toBe("none");
    await admin.query("insert into platform_connection (tenant_id, platform, external_account, credentials_enc, status) values ($1, 'shopify', 'gone.myshopify.com', ''::bytea, 'revoked')", [TENANT_A]);
    expect(await why()).toBe("disconnected");
    await admin.query("update platform_connection set status = 'active' where tenant_id = $1 and platform = 'shopify'", [TENANT_A]);
    expect(await why()).toBeUndefined();
  });
});
