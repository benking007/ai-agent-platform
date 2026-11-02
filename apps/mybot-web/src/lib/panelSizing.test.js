import assert from 'node:assert/strict';
import test from 'node:test';
import { fitPanels, investmentMinWidth, INVESTMENT_VISIBILITY_STORAGE_KEY, keyboardPanelWidth, normalizeRailWidth, PANEL_STORAGE_KEY, pointerPanelWidth, readInvestmentVisibility, readPanelPreferences, settlePanelWidth, writeInvestmentVisibility, writePanelPreferences } from './panelSizing.js';

test('investment sidebar restores both open and closed choices across fresh reads', () => {
  const rows = new Map();
  const storage = { getItem: (key) => rows.get(key), setItem: (key, value) => rows.set(key, value) };
  assert.deepEqual(readInvestmentVisibility(storage), { desktop: true, mobile: false });
  for (const open of [false, true, false]) {
    writeInvestmentVisibility('desktop', open, storage);
    assert.deepEqual(readInvestmentVisibility(storage), { desktop: open, mobile: false });
  }
});
test('mobile and desktop visibility choices do not overwrite each other or saved widths', () => {
  const rows = new Map([[PANEL_STORAGE_KEY, '{"left":320,"right":410}']]);
  const storage = { getItem: (key) => rows.get(key), setItem: (key, value) => rows.set(key, value) };
  writeInvestmentVisibility('desktop', false, storage);
  writeInvestmentVisibility('mobile', true, storage);
  assert.deepEqual(readInvestmentVisibility(storage), { desktop: false, mobile: true });
  writePanelPreferences(storage, { left: 390, right: 520 });
  assert.deepEqual(readInvestmentVisibility(storage), { desktop: false, mobile: true });
  writeInvestmentVisibility('mobile', false, storage);
  assert.deepEqual(readInvestmentVisibility(storage), { desktop: false, mobile: false });
  assert.deepEqual(readPanelPreferences(storage), { left: 390, right: 520 });
});
test('invalid or inaccessible sidebar visibility preferences fall back without breaking controls', () => {
  for (const raw of ['invalid', 'null', '[]', '{"desktop":"false","mobile":1}']) {
    assert.deepEqual(readInvestmentVisibility({ getItem: () => raw }), { desktop: true, mobile: false });
  }
  const blocked = { getItem() { throw new Error('blocked'); }, setItem() { throw new Error('blocked'); } };
  assert.deepEqual(readInvestmentVisibility(blocked), { desktop: true, mobile: false });
  assert.doesNotThrow(() => writeInvestmentVisibility('desktop', false, blocked));
  const rows = new Map([[INVESTMENT_VISIBILITY_STORAGE_KEY, '{"desktop":false,"mobile":true}']]);
  const storage = { getItem: (key) => rows.get(key), setItem: (key, value) => rows.set(key, value) };
  writeInvestmentVisibility('unknown', true, storage);
  writeInvestmentVisibility('desktop', 'false', storage);
  assert.deepEqual(readInvestmentVisibility(storage), { desktop: false, mobile: true });
});

test('settled widths preserve the 240px expanded minimum and cap at 400', () => {
  for (const value of [null, undefined, NaN, Infinity, -3, 88, 239]) assert.equal(normalizeRailWidth(value), 88);
  assert.equal(normalizeRailWidth(240), 240);
  assert.equal(normalizeRailWidth(241), 241);
  assert.equal(normalizeRailWidth(999), 400);
});
test('live pointer widths follow the original anchor without snapping, and right drag is reversed', () => {
  const left = { side: 'left', start: 400, startX: 400, minimum: 88, maximum: 400 };
  assert.equal(pointerPanelWidth({ ...left, clientX: 240 }), 240);
  assert.equal(pointerPanelWidth({ ...left, clientX: 150 }), 150);
  assert.equal(pointerPanelWidth({ ...left, clientX: 300 }), 300);
  assert.equal(pointerPanelWidth({ ...left, clientX: 700 }), 400);
  assert.equal(pointerPanelWidth({ ...left, clientX: -200 }), 88);
  assert.equal(pointerPanelWidth({ side: 'right', start: 300, startX: 1140, clientX: 910, minimum: 300, maximum: 530 }), 530);
});
test('short outward drags open to 240 on release; only inward drags collapse an open rail', () => {
  const left = { side: 'left', minimum: 88, maximum: 400 };
  for (const width of [89, 140, 239, 240]) assert.equal(settlePanelWidth({ ...left, start: 88, width }), 240);
  assert.equal(settlePanelWidth({ ...left, start: 88, width: 88 }), 88);
  for (const width of [88, 200, 239, 240]) assert.equal(settlePanelWidth({ ...left, start: 320, width }), 88);
  for (const width of [241, 280, 320, 400]) assert.equal(settlePanelWidth({ ...left, start: 320, width }), width);
  assert.equal(settlePanelWidth({ ...left, start: 240, width: 240 }), 240);
  assert.equal(settlePanelWidth({ ...left, start: 240, width: 239 }), 88);
  assert.equal(settlePanelWidth({ ...left, start: 320, width: 240.4 }), 240);
  assert.equal(settlePanelWidth({ ...left, start: 240, width: 239.6 }), 88);
  assert.equal(settlePanelWidth({ ...left, start: 88, width: 88.1 }), 240);
  assert.equal(settlePanelWidth({ ...left, maximum: 88, start: 88, width: 130 }), 88);
});
test('right release always keeps the pointer width except for minimum and maximum bounds', () => {
  for (const start of [300, 410, 530]) {
    for (const width of [300, 305, 410, 527, 530]) assert.equal(settlePanelWidth({ side: 'right', start, width, minimum: 300, maximum: 530 }), width);
    assert.equal(settlePanelWidth({ side: 'right', start, width: 200, minimum: 300, maximum: 530 }), 300);
    assert.equal(settlePanelWidth({ side: 'right', start, width: 600, minimum: 300, maximum: 530 }), 530);
  }
});
test('new desktop sessions expand both columns while retaining explicit saved widths', () => {
  const preferences = readPanelPreferences();
  assert.deepEqual(preferences, { left: 280, right: null });
  const layout = fitPanels(preferences, 1280, true);
  assert.equal(layout.left, 280);
  assert.equal(layout.right, 300);
  assert.ok(1280 - layout.left - layout.right - 10 >= 360);
  assert.equal(fitPanels(preferences, 390, false).compact, true);
  assert.equal(readPanelPreferences({ getItem: () => '{"left":88}' }).left, 88);
});
test('saved panel dimensions are validated and blocked storage is harmless', () => {
  const rows = new Map(); const storage = { getItem: (key) => rows.get(key), setItem: (key, value) => rows.set(key, value) };
  writePanelPreferences(storage, { left: 390, right: 720 });
  assert.deepEqual(readPanelPreferences(storage), { left: 390, right: 530 });
  assert.deepEqual(readPanelPreferences({ getItem() { throw new Error('blocked'); } }), { left: 280, right: null });
  writePanelPreferences({ setItem() { throw new Error('blocked'); } }, { left: 300 });
  assert.deepEqual(readPanelPreferences({ getItem: () => '{"left":"400","right":false}' }), { left: 280, right: null });
});
test('responsive sizing protects the conversation without changing saved preferences', () => {
  const preferences = { left: 400, right: 530 };
  assert.equal(fitPanels(preferences, 1600, true).right, 530);
  const narrow = fitPanels(preferences, 900, true);
  assert.equal(narrow.left, 250); assert.equal(narrow.right, 280);
  assert.ok(900 - narrow.left - narrow.right - 10 >= 360);
  const edge = fitPanels(preferences, 721, true);
  assert.equal(edge.left, 88); assert.equal(edge.right, 280);
  assert.equal(fitPanels(preferences, 1600, true).left, 400);
  assert.deepEqual(preferences, { left: 400, right: 530 });
});
test('a preview follows widths below 240 and drag limits never borrow space from the other panel', () => {
  const preferences = { left: 88, right: 530 };
  const start = fitPanels(preferences, 1280, true);
  assert.equal(start.leftMax, 380);
  for (const left of [120, 239, 240, 320, 380]) {
    const live = fitPanels({ left, right: start.right }, 1280, true, 'left');
    assert.equal(live.left, left);
    assert.equal(live.right, 530);
  }
  const resized = fitPanels({ left: 380, right: 530 }, 1280, true);
  const collapsed = fitPanels({ left: 88, right: resized.right }, 1280, true);
  assert.equal(collapsed.right, 530);
  const constrained = fitPanels({ left: 400, right: 530 }, 1280, true);
  assert.equal(constrained.right, 510);
  assert.equal(fitPanels({ left: 88, right: constrained.right }, 1280, true).right, 510);
  assert.equal(fitPanels({ left: 400, right: 530 }, 890, true).left, 240);
});
test('right sidebar retains current 280/300 responsive minimum and a 530 maximum', () => {
  assert.equal(investmentMinWidth(1000), 280); assert.equal(investmentMinWidth(1001), 300);
  assert.equal(fitPanels({ left: 88, right: null }, 1280, true).right, 300);
  assert.equal(fitPanels({ left: 88, right: 900 }, 2000, true).right, 530);
  assert.equal(fitPanels({ left: 400, right: 530 }, 390, true).compact, true);
});
test('keyboard separator can open a collapsed rail and reverses direction on right', () => {
  const left = { side: 'left', value: 88, maximum: 400, minimum: 88 };
  assert.equal(keyboardPanelWidth({ ...left, key: 'ArrowRight' }), 240);
  assert.equal(keyboardPanelWidth({ ...left, value: 240, key: 'ArrowLeft' }), 88);
  assert.equal(keyboardPanelWidth({ ...left, key: 'End' }), 400);
  assert.equal(keyboardPanelWidth({ ...left, key: 'Tab' }), null);
  assert.equal(keyboardPanelWidth({ side: 'right', value: 400, minimum: 300, maximum: 530, key: 'ArrowLeft' }), 410);
});
