import assert from 'node:assert/strict';
import test from 'node:test';
import { handleDialogKey, isDialogBackdrop } from './dialogFocus.js';

function fixture() {
  const focused = [];
  const node = (id, hidden = false) => ({ id, focus() { focused.push(id); }, closest() { return hidden; }, getClientRects() { return [1]; } });
  const first = node('close'); const last = node('submit'); const hidden = node('hidden', true);
  return { first, last, hidden, focused, container: { querySelectorAll: () => [first, hidden, last], contains: (value) => [first, last].includes(value), focus() { focused.push('panel'); } } };
}
function key(extra = {}) { return { key: 'Tab', prevented: false, stopped: false, preventDefault() { this.prevented = true; }, stopPropagation() { this.stopped = true; }, ...extra }; }

test('drawer Escape closes once but IME composition Escape does not dismiss', () => {
  let closed = 0;
  const event = key({ key: 'Escape' });
  assert.equal(handleDialogKey(event, null, () => closed++), true);
  assert.equal(closed, 1); assert.equal(event.prevented, true); assert.equal(event.stopped, true);
  assert.equal(handleDialogKey(key({ key: 'Escape', isComposing: true }), null, () => closed++), false);
  assert.equal(closed, 1);
});

test('drawer Tab traps in both directions and ignores hidden controls', () => {
  const f = fixture();
  assert.equal(handleDialogKey(key(), f.container, () => {}, f.last), true);
  assert.deepEqual(f.focused, ['close']);
  assert.equal(handleDialogKey(key({ shiftKey: true }), f.container, () => {}, f.first), true);
  assert.deepEqual(f.focused, ['close', 'submit']);
  assert.equal(handleDialogKey(key(), f.container, () => {}, f.first), false);
  assert.equal(handleDialogKey(key(), f.container, () => {}, { id: 'outside' }), true);
  assert.equal(f.focused.at(-1), 'close');
});

test('drawer with no focusable control holds focus on its panel', () => {
  const f = fixture(); f.container.querySelectorAll = () => [];
  assert.equal(handleDialogKey(key(), f.container, () => {}, null), true);
  assert.deepEqual(f.focused, ['panel']);
});

test('only the backdrop itself dismisses; clicking panel or its child does not', () => {
  const backdrop = {}; const panel = {};
  assert.equal(isDialogBackdrop({ target: backdrop, currentTarget: backdrop }), true);
  assert.equal(isDialogBackdrop({ target: panel, currentTarget: backdrop }), false);
});
