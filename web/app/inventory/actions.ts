/** What the Inventory page asks the server to do (lib/server/calls.ts). `stop` gives a file up when the person presses Stop. */
import { call } from "@/lib/call";
import type { PlanResult, PromoResult } from "@/lib/inventory/export";
import type { OrdersResult, RecalculateResult } from "@/lib/inventory/orders";
import type { ExportActionResult } from "@/lib/report/action-types";

export const loadPlanAction = (raw: unknown) => call<PlanResult>("loadPlan", raw);
export const addPromoAction = (raw: unknown) => call<PromoResult>("addPromo", raw);
export const removePromoAction = (raw: unknown) => call<PromoResult>("removePromo", raw);
export const exportPurchaseOrdersAction = (raw: unknown, stop?: AbortSignal) => call<ExportActionResult>("exportPurchaseOrders", raw, stop);
export const loadOrdersAction = (raw: unknown) => call<OrdersResult>("loadOrders", raw);
export const createOrderAction = (raw: unknown) => call<OrdersResult>("createOrder", raw);
export const createShortOrderAction = (raw: unknown) => call<OrdersResult>("createShortOrder", raw);
export const moveOrderAction = (raw: unknown) => call<OrdersResult>("moveOrder", raw);
export const setExpectedDateAction = (raw: unknown) => call<OrdersResult>("setExpectedDate", raw);
export const receiveOrderAction = (raw: unknown) => call<OrdersResult>("receiveOrder", raw);
export const correctReceiptAction = (raw: unknown) => call<OrdersResult>("correctReceipt", raw);
export const editOrderAction = (raw: unknown) => call<OrdersResult>("editOrder", raw);
export const exportOrderAction = (raw: unknown, stop?: AbortSignal) => call<ExportActionResult>("exportOrder", raw, stop);
export const recalculatePlanAction = (raw: unknown) => call<RecalculateResult>("recalculatePlan", raw);
export const downloadWorkbookAction = (raw: unknown, stop?: AbortSignal) => call<ExportActionResult>("downloadWorkbook", raw, stop);
