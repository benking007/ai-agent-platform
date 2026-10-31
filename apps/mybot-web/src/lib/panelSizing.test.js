import assert from 'node:assert/strict';
import test from 'node:test';
import { fitPanels, investmentMinWidth, keyboardPanelWidth, normalizeRailWidth, pointerPanelWidth, readPanelPreferences, writePanelPreferences } from './panelSizing.js';

test('rail collapses at 240 and expands only above the threshold, capped at 400', () => {
  for (const value of [null, undefined, NaN, Infinity, -3, 88, 239, 240]) assert.equal(normalizeRailWidth(value), 88);
  assert.equal(normalizeRailWidth(241), 241);
  assert.equal(normalizeRailWidth(999), 400);
});
test('pointer delta uses the original anchor even when the left rail snaps, and right drag is reversed', () => {
  const left = { side: 'left', start: 400, startX: 400, minimum: 88, maximum: 400 };
  assert.equal(normalizeRailWidth(pointerPanelWidth({ ...left, clientX: 240 })), 88);
  assert.equal(normalizeRailWidth(pointerPanelWidth({ ...left, clientX: 300 })), 300);
  assert.equal(pointerPanelWidth({ ...left, clientX: 700 }), 400);
  assert.equal(pointerPanelWidth({ ...left, clientX: -200 }), 88);
  assert.equal(pointerPanelWidth({ side: 'right', start: 300, startX: 1140, clientX: 910, minimum: 300, maximum: 530 }), 530);
});
test('saved panel dimensions are validated and blocked storage is harmless', () => {
  const rows = new Map(); const storage = { getItem: (key) => rows.get(key), setItem: (key, value) => rows.set(key, value) };
  writePanelPreferences(storage, { left: 390, right: 720 });
  assert.deepEqual(readPanelPreferences(storage), { left: 390, right: 530 });
  assert.deepEqual(readPanelPreferences({ getItem() { throw new Error('blocked'); } }), { left: 88, right: null });
  writePanelPreferences({ setItem() { throw new Error('blocked'); } }, { left: 300 });
  assert.deepEqual(readPanelPreferences({ getItem: () => '{"left":"400","right":false}' }), { left: 88, right: null });
});
test('responsive sizing protects the conversation without changing saved preferences', () => {
  const preferences = { left: 400, right: 530 };
  assert.equal(fitPanels(preferences, 1600, true).right, 530);
  const narrow = fitPanels(preferences, 900, true);
  assert.equal(narrow.left, 260); assert.equal(narrow.right, 280);
  assert.ok(900 - narrow.left - narrow.right >= 360);
  const edge = fitPanels(preferences, 721, true);
  assert.equal(edge.left, 88); assert.equal(edge.right, 280);
  assert.equal(fitPanels(preferences, 1600, true).left, 400);
  assert.deepEqual(preferences, { left: 400, right: 530 });
});
test('right sidebar retains current 280/300 responsive minimum and a 530 maximum', () => {
  assert.equal(investmentMinWidth(1000), 280); assert.equal(investmentMinWidth(1001), 300);
  assert.equal(fitPanels({ left: 88, right: null }, 1280, true).right, 300);
  assert.equal(fitPanels({ left: 88, right: 900 }, 2000, true).right, 530);
  assert.equal(fitPanels({ left: 400, right: 530 }, 390, true).compact, true);
});
test('keyboard separator can open a collapsed rail and reverses direction on right', () => {
  const left = { side: 'left', value: 88, maximum: 400, minimum: 88 };
  assert.equal(keyboardPanelWidth({ ...left, key: 'ArrowRight' }), 241);
  assert.equal(keyboardPanelWidth({ ...left, value: 241, key: 'ArrowLeft' }), 88);
  assert.equal(keyboardPanelWidth({ ...left, key: 'End' }), 400);
  assert.equal(keyboardPanelWidth({ ...left, key: 'Tab' }), null);
  assert.equal(keyboardPanelWidth({ side: 'right', value: 400, minimum: 300, maximum: 530, key: 'ArrowLeft' }), 410);
});
