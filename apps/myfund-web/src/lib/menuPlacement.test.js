import assert from 'node:assert/strict';
import test from 'node:test';

import { shouldOpenMenuUp } from './menuPlacement.js';

test('model menu opens below when the remaining viewport height is sufficient', () => {
  assert.equal(shouldOpenMenuUp({ bottom: 120 }, 160, 400), false);
});

test('model menu opens above when it would overflow the viewport bottom', () => {
  assert.equal(shouldOpenMenuUp({ bottom: 320 }, 120, 400), true);
});

test('model menu stays below when it exactly fits the viewport', () => {
  assert.equal(shouldOpenMenuUp({ bottom: 280 }, 120, 400), false);
});
