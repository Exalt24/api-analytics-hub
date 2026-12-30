// LIFESPAN: permanent
// Read back on the REAL development store: the order quantity limit through the Storefront API and the theme's own cart.
// The sample product carries custom.max_per_order = 3 and the validation is switched on. Changes nothing but a test cart.
//   STOREFRONT_TOKEN=... STORE_PASSWORD=... node extensions/order-quantity-limit/live_check.mjs
import assert from 'node:assert';

const origin = 'https://dac-dev-store.myshopify.com';
const variant = '48398948630749'; // Selling Plans Ski Wax
const message = 'You can order at most 3 of Selling Plans Ski Wax.';
const { STOREFRONT_TOKEN, STORE_PASSWORD } = process.env;
if (!STOREFRONT_TOKEN || !STORE_PASSWORD) throw new Error('set STOREFRONT_TOKEN and STORE_PASSWORD');

const cartCreate = async (quantity) =>
  (await (await fetch(`${origin}/api/2026-07/graphql.json`, {
    method: 'POST',
    headers: { 'X-Shopify-Storefront-Access-Token': STOREFRONT_TOKEN, 'Content-Type': 'application/json' },
    body: JSON.stringify({
      query: 'mutation($i:CartInput){ cartCreate(input:$i){ cart{ totalQuantity } userErrors{ message } } }',
      variables: { i: { lines: [{ merchandiseId: `gid://shopify/ProductVariant/${variant}`, quantity }] } },
    }),
  })).json()).data.cartCreate;

assert.strictEqual((await cartCreate(3)).cart.totalQuantity, 3);
assert.deepStrictEqual((await cartCreate(4)).userErrors, [{ message }]);
console.log('PASS  Storefront API: three are accepted, four are refused with the message');

const jar = new Map();
const keep = (res) => { for (const line of res.headers.getSetCookie()) { const [pair] = line.split(';'); const i = pair.indexOf('='); jar.set(pair.slice(0, i), pair.slice(i + 1)); } };
const cookie = () => [...jar].map(([k, v]) => `${k}=${v}`).join('; ');
keep(await fetch(`${origin}/password`, { redirect: 'manual' }));
keep(await fetch(`${origin}/password`, { method: 'POST', redirect: 'manual', headers: { 'content-type': 'application/x-www-form-urlencoded', cookie: cookie() }, body: new URLSearchParams({ form_type: 'storefront_password', utf8: '\u2713', password: STORE_PASSWORD }) }));
const add = async (quantity) => {
  const res = await fetch(`${origin}/cart/add.js`, { method: 'POST', headers: { 'content-type': 'application/json', accept: 'application/json', cookie: cookie() }, body: JSON.stringify({ items: [{ id: Number(variant), quantity }] }) });
  keep(res);
  const text = await res.text();
  assert.ok(text.startsWith('{'), `cart/add.js answered ${res.status} with a page, not JSON: ${text.slice(0, 80)}`);
  return { status: res.status, body: JSON.parse(text) };
};
assert.strictEqual((await add(3)).status, 200);
const over = await add(1);
assert.deepStrictEqual([over.status, over.body.message], [422, message]);
console.log('PASS  theme cart: the fourth unit is refused with the message');
