/** Words and figures for the Inventory page, kept out of the component so they are tested on their own. */
import type { Label, LineStatus, Shortage } from "@/lib/inventory/data";
import type { OrderStatus } from "@/lib/inventory/input";

export const LABEL_TEXT: Record<Label, string> = {
  best_seller: "Best seller",
  rising: "Rising",
  slow_mover: "Slow mover",
  steady: "Steady",
};

export const SHORTAGE_TEXT: Record<Shortage, string> = {
  out_of_stock: "Out of stock",
  cover_below_lead_time: "Cover under lead time",
  stockout_projected: "Stockout projected",
};

export const STATUS_TEXT: Record<LineStatus, string> = {
  ok: "",
  no_supplier: "No supplier set",
  untracked: "Stock not tracked",
  no_stock_reading: "No stock reading yet",
};

/** Days of cover to one decimal; a variant that does not sell has no cover to state. */
export function coverText(days: number | null): string {
  return days === null ? "no sales" : days.toFixed(1);
}

export function velocityText(perDay: number): string {
  return perDay.toFixed(2);
}

/** The trend against the prior window: a ratio such as 2.0x, or "new" when nothing sold before. */
export function trendText(ratio: number | null, label: Label): string {
  if (ratio === null) return label === "rising" ? "new" : "-";
  return `${ratio.toFixed(1)}x`;
}

export type LabelFilter = Label | "all" | "short" | "reorder";

export const FILTERS: { value: LabelFilter; text: string }[] = [
  { value: "all", text: "Everything" },
  { value: "short", text: "Shortages" },
  { value: "reorder", text: "To reorder" },
  { value: "best_seller", text: "Best sellers" },
  { value: "rising", text: "Rising" },
  { value: "slow_mover", text: "Slow movers" },
  { value: "steady", text: "Steady" },
];

export function matchesFilter(line: { label: Label; shortage: Shortage | null; needsReorder: boolean; suggestedQty: number }, filter: LabelFilter): boolean {
  if (filter === "all") return true;
  if (filter === "short") return line.shortage !== null;
  if (filter === "reorder") return line.needsReorder && line.suggestedQty > 0;
  return line.label === filter;
}

/** What the sales rate rests on, for the table's tooltip: days counted of the window, with the days it could not sell and the days assumed. */
export function basisText(counted: number, window: number, out: number, unknown: number): string {
  return `${counted} of ${window} days counted; ${out} out of stock, ${unknown} assumed on sale`;
}

export const ORDER_STATUS_TEXT: Record<OrderStatus, string> = {
  draft: "Draft",
  ordered: "Ordered",
  confirmed: "Confirmed",
  shipped: "Shipped",
  partly_received: "Partly received",
  received: "Received",
  cancelled: "Cancelled",
};

/** The button that moves an order to a status. */
export const ORDER_ACTION_TEXT: Record<OrderStatus, string> = {
  draft: "",
  ordered: "Place order",
  confirmed: "Mark confirmed",
  shipped: "Mark shipped",
  partly_received: "",
  received: "",
  cancelled: "Cancel order",
};

/** What is on the way to a variant, for the planning table: the quantity, where it came from, and the date or that it is late. */
export function inboundText(line: { incoming: number; inboundSource: "orders" | "shopify" | "none"; inboundExpectedOn: string | null; inboundLate: boolean }): string {
  if (line.incoming <= 0) return "";
  const date = line.inboundExpectedOn === null ? "" : line.inboundLate ? `, was due ${line.inboundExpectedOn}` : `, due ${line.inboundExpectedOn}`;
  return `+${line.incoming} inbound${date}`;
}

/** Said where there is no plan yet. Sync now does not read stock, so it must not be offered as the way to get one. */
export const NO_PLAN = "There is no stock plan for this account yet. Sync now on the dashboard reads orders and sales, not stock. The person who runs this server loads the stock and makes the first plan, so ask them.";
