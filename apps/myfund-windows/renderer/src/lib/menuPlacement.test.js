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

test('home hero composer menu opens down when the trigger is near the viewport top', () => {
  assert.equal(shouldOpenMenuUp({ top: 48, bottom: 120 }, 336, 800), false);
});

test('chat dock composer menu keeps opening up near the viewport bottom', () => {
  assert.equal(shouldOpenMenuUp({ top: 680, bottom: 740 }, 336, 800), true);
});
