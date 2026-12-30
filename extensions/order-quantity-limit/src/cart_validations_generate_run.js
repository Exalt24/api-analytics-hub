// Cart and checkout validation: a product with a custom.max_per_order metafield cannot be bought above that number, counted
// across all of its variants and cart lines. A product without the metafield, or with a value that is not a whole number
// above zero, has no limit.
export function cartValidationsGenerateRun(input) {
  const totals = new Map();
  for (const line of input.cart.lines) {
    if (line.merchandise.__typename !== 'ProductVariant') continue;
    const { product } = line.merchandise;
    const limit = Number(product.maxPerOrder?.value);
    if (!Number.isInteger(limit) || limit < 1) continue;
    const seen = totals.get(product.id) || { title: product.title, limit, quantity: 0 };
    seen.quantity += line.quantity;
    totals.set(product.id, seen);
  }
  const errors = [...totals.values()]
    .filter((p) => p.quantity > p.limit)
    .map((p) => ({ message: `You can order at most ${p.limit} of ${p.title}.`, target: '$.cart' }));
  return { operations: [{ validationAdd: { errors } }] };
}
