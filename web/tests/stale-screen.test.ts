/**
 * A press is made against what the screen showed. Every call the pages can make is listed here with how it stands when that is no longer
 * true, so a new one cannot be added without saying. A change to something that exists carries what was shown, and is refused without it.
 */
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { createOrderSchema, createShortOrderSchema,editOrderSchema, expectedDateSchema, correctionSchema, moveOrderSchema, receiptSchema } from "@/lib/inventory/input";
import { CALLS } from "@/lib/server/calls";

const base = { apiKey: "aah_some_key_1", orderId: "11111111-1111-4111-8111-111111111111" };

/** The calls that change something that exists: a request that says what was shown, and the same request without saying it. */
const CARRIES: Record<string, { schema: { safeParse: (raw: unknown) => { success: boolean } }; shown: object; bare: object }> = {
  createOrder: { schema: createOrderSchema, shown: { ...base, supplier: "Acme Goods", seen: "s" }, bare: { ...base, supplier: "Acme Goods" } },
  createShortOrder: { schema: createShortOrderSchema, shown: { apiKey: base.apiKey, variantId: base.orderId, quantity: 60 }, bare: { apiKey: base.apiKey, variantId: base.orderId } },
  moveOrder: { schema: moveOrderSchema,shown: { ...base, to: "ordered", seen: "s" }, bare: { ...base, to: "ordered" } },
  setExpectedDate: { schema: expectedDateSchema, shown: { ...base, expectedOn: "2026-12-01", seen: "s" }, bare: { ...base, expectedOn: "2026-12-01" } },
  receiveOrder: { schema: receiptSchema, shown: { ...base, lines: [{ lineId: 1, quantity: 1, received: 0 }] }, bare: { ...base, lines: [{ lineId: 1, quantity: 1 }] } },
  correctReceipt: { schema: correctionSchema, shown: { ...base, lineId: 1, quantity: 1, received: 1 }, bare: { ...base, lineId: 1, quantity: 1 } },
  editOrder: { schema: editOrderSchema, shown: { ...base, lines: [{ lineId: 1, quantity: 2, seen: 1 }] }, bare: { ...base, lines: [{ lineId: 1, quantity: 2 }] } },
};

const READS = "reads only";
const NEW = "makes something new and changes nothing that was there";
const ONE = "takes away one named thing that cannot have changed since";
const OTHERS: Record<string, string> = {
  account: READS,
  loadPlan: READS,
  loadOrders: READS,
  exportPurchaseOrders: READS,
  exportOrder: READS,
  downloadWorkbook: READS,
  exportCsv: READS,
  exportXlsx: READS,
  exportPdf: READS,
  addPromo: NEW,
  createUploadUrl: NEW,
  removePromo: ONE,
  recalculatePlan: "works from what is stored, not from what was shown",
};

/** The presses that go straight to the backend (lib/api.ts). */
const BACKEND: Record<string, string> = {
  newClientKey: NEW,
  testMail: "sends one message to the saved address and changes nothing that is shown",
  createSigning: NEW,
  withdrawSigning: "the backend refuses a request that is no longer waiting",
  saveMailSchedule: "carries the setting shown (tests/test_live_use_db.py)",
  createKey: NEW,
  revokeKey: ONE,
  connectStore: NEW,
  replaceStoreToken: "the screen shows no token to be out of date, and the backend refuses a store that is no longer connected",
  disconnectStore: ONE,
  removeStore: ONE,
  readStock: "reads what the store says now, not what was shown",
  saveSupplier: "sets the one supplier named, and only the products ticked, whatever they were",
  clearSupplier: "takes the supplier off only the products ticked, whichever it was",
  removeSupplier: "removes the one supplier named, and one already gone is refused",
  removeSpendCap: "takes the cap off one campaign, which is the same however often it is sent",
  connectPlatform: NEW,
  connectSocial: NEW,
  removeSocial: ONE,
  queuePost: NEW,
  cancelPost: "the backend refuses a post that is no longer waiting",
  changePost: "what the boxes were drawn from is sent along, and the backend refuses when it was changed (tests/test_social_db.py)",
  countSegments: "reads only: it counts the words sent with it",
  sendText: NEW,
  recordOptIn: NEW,
  addBrand: NEW,
  addCampaign: NEW,
  linkNumber: NEW,
  ruleRegistration: "sets the one status named, whatever it was",
  replaceCredentials: "the screen shows no credential to be out of date, and the backend refuses a connection that is gone or another account",
  recordStop: "records one person's request, which is the same however often it is sent",
  removeStop: ONE,
  removeOptIn: ONE,
  eraseRecipient: "wipes what is held for the one number typed, which is the same however often it is asked",
  changeBrand: "what the boxes were drawn from is sent along, and the backend refuses when it was changed (tests/test_sms_db.py)",
  changeCampaign: "what the boxes were drawn from is sent along, and the backend refuses when it was changed (tests/test_sms_db.py)",
  removeRegistration: "takes away one named thing, and the backend refuses while something still hangs on it",
  unlinkNumber: ONE,
  addClient: NEW,
  syncNow: "works from what is stored, not from what was shown",
  connectTool: "checks the credential with the vendor before keeping it, whatever the screen showed",
  disconnectTool: ONE,
  addShipment: "an order sent again unchanged is left alone, and an edit that names a number the order no longer has is refused",
  removeShipment: "takes one order off the list by its number, and a second press finds none",
  editReceipt: "sends only what was changed against what was shown",
  removeReceipt: "takes one receipt off the list, and a second press finds none",
  dismissSkipped: "clears one note about a file, and a second press finds none",
  unhideComment: "shows one comment again, and only one that is still hidden",
  reopenComment: "puts one comment back in the list, and only one that was left or shown again",
  addReceipt: "the same file is one row however often it is sent",
  readInbox: "works from what is stored, not from what was shown",
  confirmReceipt: "the figures shown are sent along, and the backend refuses when they were changed",
  newAdPlan: NEW,
  applyAdPlan: "the backend refuses a plan that is old or has a newer one, and reads each object again before writing it",
  createCampaign: "one campaign per name: a second press finds the first",
  setAdStatus: "sets a named state on one object, which is the same however often it is sent",
  setSpendCap: "sets a stated amount on one campaign, which is the same however often it is sent",
  saveCommentRules: "what the boxes were drawn from is sent along, and the backend refuses when it was changed (tests/test_automations_db.py)",
  sweepComments: "works from what is stored, not from what was shown",
  resolveComment: "the backend refuses a comment that was already dealt with",
  readDisputes: "works from what is stored, not from what was shown",
  saveDisputeFacts: "adds the facts typed and leaves the others",
  resumeSync: "switches the schedule on, and the backend refuses a connection that is no longer active",
};

describe("a press made on a page that may be out of date", () => {
  it("is accounted for, for every call this server takes", () => {
    expect(Object.keys(CALLS).sort()).toEqual([...Object.keys(CARRIES), ...Object.keys(OTHERS)].sort());
  });

  it.each(Object.entries(CARRIES))("%s is not made without saying what was shown", (_name, { schema, shown, bare }) => {
    expect(schema.safeParse(shown).success).toBe(true);
    expect(schema.safeParse(bare).success).toBe(false);
  });

  it("is accounted for, for every change sent to the backend", () => {
    const source = readFileSync("lib/api.ts", "utf8").replace(/\r\n/g, "\n");
    const table = source.slice(source.indexOf("export const api = {"));
    const entries = table.split(/\n(?= {2}\w+:)/).slice(1);
    const changing = entries.filter((e) => e.includes('method: "POST"')).map((e) => e.trim().split(":")[0]);
    expect(changing.sort()).toEqual(Object.keys(BACKEND).sort());
    expect(source).toContain("saveMailSchedule: (body: MailSchedule & { seen: MailSchedule | null })");
  });
});
