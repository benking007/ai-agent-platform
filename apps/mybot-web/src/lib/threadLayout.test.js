import assert from 'node:assert/strict';
import test from 'node:test';

import { shouldPinThreadEnd } from './threadLayout.js';

test('empty hero stays centered', () => {
  assert.equal(shouldPinThreadEnd({ itemCount: 0 }), false);
  assert.equal(shouldPinThreadEnd({ itemCount: 0, fromEmpty: true }), false);
  assert.equal(shouldPinThreadEnd({ itemCount: 0, hadHistory: true }), false);
});

test('first send in an empty chat keeps the hero slot until the thread overflows', () => {
  assert.equal(shouldPinThreadEnd({
    itemCount: 2,
    fromEmpty: true,
    hadHistory: false,
    overflows: false,
  }), false);
  assert.equal(shouldPinThreadEnd({
    itemCount: 3,
    fromEmpty: true,
    overflows: true,
  }), true);
});

test('a thread that already has history stays bottom-aligned', () => {
  assert.equal(shouldPinThreadEnd({
    itemCount: 2,
    fromEmpty: false,
    hadHistory: true,
    overflows: false,
  }), true);
  assert.equal(shouldPinThreadEnd({
    itemCount: 4,
    fromEmpty: true,
    hadHistory: true,
    overflows: false,
  }), true);
});

test('messages that did not start from the empty hero pin to the end', () => {
  assert.equal(shouldPinThreadEnd({ itemCount: 2 }), true);
});
