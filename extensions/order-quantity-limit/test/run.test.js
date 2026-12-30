import assert from 'node:assert';
import { test } from 'node:test';
import { cartValidationsGenerateRun } from '../src/cart_validations_generate_run.js';

const line = (id, quantity, max, title = 'Wax') => ({
  quantity,
  merchandise: { __typename: 'ProductVariant', product: { id, title, maxPerOrder: max === undefined ? null : { value: max } } },
});
const errors = (...lines) => cartValidationsGenerateRun({ cart: { lines } }).operations[0].validationAdd.errors;

test('at the limit passes, one over is blocked with the product and the number', () => {
  assert.deepStrictEqual(errors(line('p1', 3, '3')), []);
  assert.deepStrictEqual(errors(line('p1', 4, '3')), [{ message: 'You can order at most 3 of Wax.', target: '$.cart' }]);
});

test('variants and split lines of one product are counted together, other products apart', () => {
  assert.strictEqual(errors(line('p1', 2, '3'), line('p1', 2, '3')).length, 1);
  assert.strictEqual(errors(line('p1', 2, '3'), line('p2', 2, '3', 'Board')).length, 0);
});

test('no metafield or a value that is not a whole number above zero means no limit', () => {
  for (const bad of [undefined, '', '0', '-2', '2.5', 'many']) assert.deepStrictEqual(errors(line('p1', 9, bad)), [], String(bad));
});

test('a custom line with no variant is ignored', () => {
  assert.deepStrictEqual(errors({ quantity: 9, merchandise: { __typename: 'CustomProduct' } }), []);
});
