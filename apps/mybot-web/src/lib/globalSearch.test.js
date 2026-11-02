import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { mergeSearchGroups, searchFocusTarget, searchPage, searchQueryPrefersProducts, searchRequestKeepsGroups, searchResultOrder, searchText } from './globalSearch.js';

test('focus returns to visible trigger, never Body, inert, stale lazy or offscreen rail', () => {
  const node = (values = {}) => ({ isConnected: true, tagName: 'BUTTON', closest: () => false, getClientRects: () => [1], getBoundingClientRect: () => ({ width: 30, height: 30, right: 40, bottom: 40, left: 10, top: 10 }), ...values });
  const trigger = node(), mobile = node();
  assert.equal(searchFocusTarget(trigger, [mobile]), trigger);
  for (const stale of [node({ tagName: 'BODY' }), node({ isConnected: false }), node({ closest: () => true }), node({ getClientRects: () => [] })]) assert.equal(searchFocusTarget(stale, [trigger]), trigger);
  const offscreen = node({ getBoundingClientRect: () => ({ width: 30, height: 30, right: -10, bottom: 40, left: -40, top: 10 }) });
  assert.equal(searchFocusTarget(null, [offscreen, mobile], { width: 390, height: 900 }), mobile);
  assert.equal(searchFocusTarget(null, []), null);
});

test('search accepts only owned actionable identity shapes and distinct rows', () => {
  const row = { id: 42, bot_id: 7, category: 'analysis', title: '黄金分析' };
  const page = searchPage({ groups: { analysis: { items: [row, row, { ...row, id: 0 }, { ...row, bot_id: null }, { ...row, category: 'bot' }], has_more: true, next_offset: 12 } } });
  assert.deepEqual(page.analysis.items, [row]);
  assert.equal(page.analysis.nextOffset, 12);
  assert.equal(page.analysis.hasMore, true);
});
test('search rejects invalid cursors and caps a page while allowing product identity', () => {
  const items = Array.from({ length: 25 }, (_, index) => ({ id: index + 1, category: 'product', type: 'stock', symbol: String(600000 + index), market: 'CN', exchange: 'SH' }));
  const page = searchPage({ groups: { product: { items, has_more: true, next_offset: 'bad' } } }, 'product');
  assert.equal(page.product.items.length, 20);
  assert.equal(page.product.hasMore, false);
  assert.deepEqual(Object.keys(page), ['product']);
});
test('append merges older pages without duplicates and query replacement clears prior groups', () => {
  const old = { bot: { items: [{ id: 1, title: 'old' }], hasMore: true } };
  const incoming = { bot: { items: [{ id: 1, title: 'new' }, { id: 2 }], hasMore: false } };
  assert.deepEqual(mergeSearchGroups(old, incoming, true).bot.items, [{ id: 1, title: 'new' }, { id: 2 }]);
  assert.deepEqual(Object.keys(mergeSearchGroups(old, { product: { items: [] } })), ['product']);
});
test('a code-like query lifts product hits ahead of analysis history', () => {
  assert.deepEqual(searchResultOrder('600519'), ['product', 'bot', 'analysis', 'library']);
  assert.deepEqual(searchResultOrder('brk.b'), ['product', 'bot', 'analysis', 'library']);
  assert.equal(searchQueryPrefersProducts('AAPL'), true);
  assert.equal(searchQueryPrefersProducts('茅台'), false);
  assert.deepEqual(searchResultOrder('茅台'), ['bot', 'analysis', 'library', 'product']);
  assert.deepEqual(searchResultOrder('600519', 'analysis'), ['analysis']);
});
test('search copy covers both supported languages without raw server errors', () => {
  assert.equal(searchText('zh').analysis, '分析历史');
  assert.equal(searchText('en').product, 'Products');
  assert.equal(searchText('xx').title, '搜索');
});
test('a filter change keeps the current hits and the dialog height', () => {
  assert.equal(searchRequestKeepsGroups('600519', '600519'), true);
  assert.equal(searchRequestKeepsGroups('600519', '茅台'), false);
  const dialog = readFileSync(new URL('../components/GlobalSearchDialog.jsx', import.meta.url), 'utf8');
  const css = readFileSync(new URL('../components/globalSearch.css', import.meta.url), 'utf8');
  assert.match(dialog, /if \(!keepGroups\) setGroups\(\{\}\)/);
  assert.match(dialog, /loading && !items\.length/);
  assert.match(css, /\.global-search-dialog \{[^}]*height: min\(680px, calc\(100dvh - 48px\)\)/);
});
test('catalogue products accept stable identities and deduplicate across watchlist and catalogue', () => {
  const target = { category: 'product', type: 'hk', market: 'HK', exchange: 'HKEX', symbol: '02268', name: '药明合联' };
  const first = { ...target, id: 'product:HK:HK:HKEX:02268' };
  const page = searchPage({ groups: { product: { items: [first, { ...target, id: 16 }, { ...first, symbol: 'https://evil.test' }, { ...first, type: 'script' }, { ...first, id: 'arbitrary-url' }] } } }, 'product');
  assert.deepEqual(page.product.items, [first]);
  const second = { ...target, symbol: '00700', id: 'product:HK:HK:HKEX:00700' };
  assert.equal(mergeSearchGroups(page, { product: { items: [second] } }, true).product.items.length, 2);
});
