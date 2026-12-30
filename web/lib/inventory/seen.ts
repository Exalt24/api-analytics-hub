/**
 * What the screen showed of the thing a press changes. The page sends it with the press, and the server works out the same words from what is
 * stored now: when they differ, another tab or another person changed it since, and nothing is done. Pure, so the browser and the server share it.
 */
type ShownOrder = { status: string; expectedOn: string | null; lines: readonly { id: number; ordered: number; received: number }[] };

/** A purchase order: its status, its expected date, and what is ordered and received on each line. */
export function orderSeen(order: ShownOrder): string {
  const lines = [...order.lines].sort((a, b) => a.id - b.id).map((l) => [l.id, l.ordered, l.received]);
  return JSON.stringify([order.status, order.expectedOn, lines]);
}

type ShownDraft = { expectedOn: string; total: string | null; lines: readonly { sku: string; quantity: number }[] };

/** A supplier's draft on the plan, before an order is made of it. */
export function draftSeen(draft: ShownDraft): string {
  return JSON.stringify([draft.expectedOn, draft.total, draft.lines.map((l) => [l.sku, l.quantity])]);
}
