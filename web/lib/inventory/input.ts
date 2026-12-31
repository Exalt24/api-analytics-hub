/**
 * What an Inventory request may contain. Every call takes `unknown` (it can be POSTed to directly) and
 * these schemas decide what it is. The API key in the request names the tenant; no action accepts a tenant id.
 */
import { z } from "zod";

const KEY = z.string().min(8, "Enter your API key").max(200); // COPY-OK: the dashboard already calls it an API key

export const DAY = /^20\d{2}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$/;

export const planRequestSchema = z.object({ apiKey: KEY });
export type PlanRequest = z.infer<typeof planRequestSchema>;

export const PO_FORMATS = ["csv", "xlsx", "sheets"] as const;
export type PoFormat = (typeof PO_FORMATS)[number];

export const poRequestSchema = z.object({
  apiKey: KEY,
  format: z.enum(PO_FORMATS),
  supplier: z.string().min(1).max(120).optional(),
});
export type PoRequest = z.infer<typeof poRequestSchema>;

export const PO_EXTENSION: Record<PoFormat, string> = { csv: "csv", xlsx: "xlsx", sheets: "tsv" };
export const PO_MIME: Record<PoFormat, string> = {
  csv: "text/csv; charset=utf-8",
  xlsx: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
  sheets: "text/tab-separated-values; charset=utf-8",
};

/** A dated promotion factor entered by a person. 1.5 is half as much again as a normal day; the database holds the same bounds. */
export const promoFormSchema = z
  .object({
    sku: z.string().trim().max(80).optional(),
    startsOn: z.string().regex(DAY, "Use a date like 2026-12-01"),
    endsOn: z.string().regex(DAY, "Use a date like 2026-12-07"),
    factor: z.number({ error: "Enter the factor as a number, such as 1.5" }).gt(0, "The factor must be above 0").max(20, "The factor can be at most 20"),
    note: z.string().trim().max(200).optional(),
  })
  .refine((v) => v.endsOn >= v.startsOn, { message: "The promotion cannot end before it starts", path: ["endsOn"] })
  // the bound migrations/020 holds (promo_is_bounded), said here so it does not come back as a bare failure
  .refine((v) => Date.parse(v.endsOn) - Date.parse(v.startsOn) <= 366 * 86_400_000 || v.endsOn < v.startsOn, { message: "A promotion can run for at most a year. Pick a closer end date.", path: ["endsOn"] });
export type PromoForm = z.infer<typeof promoFormSchema>;

export const promoRequestSchema = promoFormSchema.safeExtend({ apiKey: KEY });
export type PromoRequest = z.infer<typeof promoRequestSchema>;

/** Taking back a promotion that was entered: the id is the one the save returned. */
export const promoRemoveSchema = z.object({ apiKey: KEY, promoId: z.uuid("That is not a promotion id") });

/** migrations/021: what a purchase order request may contain. The key names the tenant; no schema accepts a tenant id. */
export const ORDER_STATUSES = ["draft", "ordered", "confirmed", "shipped", "partly_received", "received", "cancelled"] as const;
export type OrderStatus = (typeof ORDER_STATUSES)[number];
/** The moves a person makes by hand. A move to partly received or received is made only by recording a receipt. */
export const MANUAL_STATUSES = ["ordered", "confirmed", "shipped", "cancelled"] as const;

const ORDER_ID = z.uuid("That is not an order id");

export const orderExportSchema = z.object({ apiKey: KEY, orderId: ORDER_ID, format: z.enum(PO_FORMATS) });

export const orderListSchema = z.object({ apiKey: KEY, status: z.enum(["open", ...ORDER_STATUSES]).optional() });

/** What the screen showed of the thing being changed (lib/inventory/seen.ts). A change that comes without it is not made. */
const SEEN = z.string("Read the page again, then press again").min(1, "Read the page again, then press again").max(100_000);

export const createOrderSchema = z.object({ apiKey: KEY, supplier: z.string().trim().min(1, "Name a supplier").max(120), seen: SEEN });
export const createShortOrderSchema = z.object({ apiKey: KEY, variantId: z.string().uuid(), quantity: z.number().int().positive().max(2_147_483_647) });

export const moveOrderSchema = z.object({
  apiKey: KEY,
  orderId: ORDER_ID,
  seen: SEEN,
  to: z.enum(MANUAL_STATUSES),
  on: z.string().regex(DAY, "Use a date like 2026-12-01").optional(),
  expectedOn: z.string().regex(DAY, "Use a date like 2026-12-01").optional(),
});

export const expectedDateSchema = z.object({ apiKey: KEY, orderId: ORDER_ID, seen: SEEN, expectedOn: z.string().regex(DAY, "Use a date like 2026-12-01") });

export const receiptSchema = z.object({
  apiKey: KEY,
  orderId: ORDER_ID,
  lines: z
    // `received` is how many the screen showed on the line: a receipt typed from a screen that is out of date is refused, or one delivery would be counted twice
    .array(z.object({ lineId: z.number().int().positive(), quantity: z.number().int("Use a whole number").positive("Receive at least 1").max(1_000_000), received: z.number().int().min(0) }))
    .min(1, "Name a line and a quantity")
    .max(200),
  allowOver: z.boolean().default(false),
  on: z.string().regex(DAY, "Use a date like 2026-12-01").optional(),
});

/** Units taken back off a line that was recorded wrongly. `received` is what the screen showed, as on a receipt. */
export const correctionSchema = z.object({
  apiKey: KEY,
  orderId: ORDER_ID,
  lineId: z.number().int().positive(),
  quantity: z.number().int("Take back whole units").positive("Take back at least 1").max(1_000_000),
  received: z.number().int().min(0),
});

/** The plan workbook. The promotion is all or nothing: a factor with both dates, or none of the three, so that no date or factor is quietly left unused. */
export const workbookFormSchema = z.object({
  apiKey: KEY,
  promoFactor: z.number({ error: "Enter the promotion factor as a number, such as 1.5" }).gt(0, "The promotion factor must be above 0").max(20, "The promotion factor can be at most 20").optional(),
  promoFrom: z.string().regex(DAY, "Use a date like 2026-12-01").optional(),
  promoTo: z.string().regex(DAY, "Use a date like 2026-12-07").optional(),
  serviceLevel: z.number().min(0.5, "At least 0.5").lt(1, "Under 1").optional(),
  reviewDays: z.number().int().min(0).max(365).optional(),
});
function wholePromotion(v: { promoFactor?: number; promoFrom?: string; promoTo?: string }, ctx: z.RefinementCtx): void {
  const parts = [
    { path: "promoFactor", value: v.promoFactor, name: "a factor" },
    { path: "promoFrom", value: v.promoFrom, name: "a start date" },
    { path: "promoTo", value: v.promoTo, name: "an end date" },
  ];
  const missing = parts.filter((p) => p.value === undefined);
  if (missing.length > 0 && missing.length < parts.length) {
    ctx.addIssue({ code: "custom", path: [missing[0].path], message: `Add ${missing.map((p) => p.name).join(" and ")} for the promotion, or leave all three empty.` });
  } else if (v.promoFrom !== undefined && v.promoTo !== undefined && v.promoTo < v.promoFrom) {
    ctx.addIssue({ code: "custom", path: ["promoTo"], message: "The promotion cannot end before it starts" });
  }
}
export const workbookSettingsSchema = workbookFormSchema.omit({ apiKey: true }).superRefine(wholePromotion);
export const workbookRequestSchema = workbookFormSchema.superRefine(wholePromotion);
export type WorkbookRequest = z.infer<typeof workbookRequestSchema>;

export const WORKBOOK_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";

/** The short number an order is named by, on its card and in its files: the start of its id. */
export const orderRef = (id: string): string => `PO-${id.slice(0, 8).toUpperCase()}`;

/** New quantities for lines of a draft order, 0 taking a line off. `seen` is what the screen showed, so a change made against an old screen is refused. */
export const editOrderSchema = z.object({
  apiKey: KEY,
  orderId: ORDER_ID,
  lines: z
    .array(z.object({ lineId: z.number().int().positive(), quantity: z.number("Enter a whole number").int("Enter a whole number").min(0, "Enter a whole number").max(1_000_000, "A quantity is at most 1,000,000"), seen: z.number().int().min(0) }))
    .min(1, "Change a quantity first")
    .max(500),
});
