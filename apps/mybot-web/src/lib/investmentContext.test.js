import assert from 'node:assert/strict';
import test from 'node:test';
import { emptyProfile, finiteNumber, formatChange, formatPrice, formatQuoteValue, isFundItem, preferredWatchlistGroup, profileChanged, profileCount, usableSearchResults, watchlistKey, fundCodeFallback } from '../features/investment/utils.js';
import { investmentEn, investmentZh } from '../features/investment/messages.js';

test('investment fields remain optional and all can be cleared', () => {
  const blank = emptyProfile();
  assert.equal(profileCount(blank), 0);
  assert.equal(profileChanged(blank, { ...blank, updated_at: '2026-10-30' }), false);
  const filled = { ...blank, risk_preference: '稳健', analysis_habits: '先看风险' };
  assert.equal(profileCount(filled), 2);
  assert.equal(profileChanged(blank, filled), true);
  assert.equal(profileChanged(filled, { ...filled, risk_preference: ' 稳健 ' }), false);
});

test('exchange ETFs stay in stocks and OTC/QDII funds stay in funds, matching myfund', () => {
  const rows = [{ type: 'fund', exchange: 'SH', code: '510300' }, { type: 'fund', exchange: 'SZSE', code: '159915' }, { type: 'fund', code: '000001' }, { type: 'us', code: 'AAPL' }, { type: 'metal', code: 'XAUUSD' }];
  assert.deepEqual(usableSearchResults(rows, false).map((row) => row.code), ['510300', '159915', 'AAPL', 'XAUUSD']);
  assert.deepEqual(usableSearchResults(rows, true).map((row) => row.code), ['000001']);
  assert.equal(isFundItem({ type: 'fund', exchange: 'OTC' }), true);
});

test('unavailable quotes never appear as zero or a fabricated move', () => {
  for (const value of [null, undefined, '', false, 'bad', Infinity]) {
    assert.equal(finiteNumber(value), null);
    assert.equal(formatChange(value), '—');
  }
  assert.equal(formatChange(0), '0.00%');
  assert.equal(formatChange(1.234), '+1.23%');
  assert.equal(formatChange(-2.5), '-2.50%');
  assert.equal(formatPrice({ type: 'fund' }, { nav_current: 1.2345, price: 99 }, 'en'), '1.2345');
  assert.equal(formatPrice({ type: 'stock' }, {}, 'zh'), '—');
});

test('stock and gold prices use two decimals while fund NAV uses four in both languages', () => {
  for (const language of ['zh', 'en']) {
    for (const type of ['stock', 'hk', 'us', 'etf', 'metal']) {
      assert.equal(formatPrice({ type }, { price: 12 }, language), '12.00');
      assert.equal(formatPrice({ type }, { price: '12.3' }, language), '12.30');
      assert.equal(formatPrice({ type }, { price: 12.346 }, language), '12.35');
    }
    assert.equal(formatPrice({ type: 'metal' }, { price: 4000 }, language), '4,000.00');
    assert.equal(formatPrice({ type: 'fund', exchange: 'SH' }, { price: 1.2345, nav_current: 9 }, language), '1.23');
    assert.equal(formatPrice({ type: 'fund' }, { nav_current: 1 }, language), '1.0000');
    assert.equal(formatPrice({ type: 'fund' }, { unit_nav: '1.2' }, language), '1.2000');
    assert.equal(formatPrice({ type: 'fund' }, { nav: 1.23456 }, language), '1.2346');
    assert.equal(formatQuoteValue(40.1, 'price', language), '40.10');
    assert.equal(formatQuoteValue(2.5, 'nav', language), '2.5000');
    assert.equal(formatQuoteValue(0, 'price', language), '0.00');
    assert.equal(formatQuoteValue(0, 'nav', language), '0.0000');
    for (const unit of ['price', 'nav']) {
      for (const value of [null, undefined, '', false, 'bad', NaN, Infinity]) {
        assert.equal(formatQuoteValue(value, unit, language), '—');
      }
    }
  }
  const quote = Object.freeze({ price: 12.346789 });
  formatPrice({ type: 'stock' }, quote, 'zh');
  assert.equal(quote.price, 12.346789);
});

test('already-added markers match canonical symbols without confusing markets or fund codes', () => {
  assert.equal(watchlistKey({ type: 'stock', symbol: '600519.SH', market: 'CN' }), watchlistKey({ type: 'stock', code: '600519', market: 'CN' }));
  assert.equal(watchlistKey({ type: 'hk', symbol: '9988.HK' }), watchlistKey({ type: 'hk', code: '09988' }));
  assert.notEqual(watchlistKey({ type: 'fund', symbol: '000001' }), watchlistKey({ type: 'stock', symbol: '000001' }));
  assert.equal(watchlistKey({ type: 'us', symbol: 'BRK.B' }), 'US:BRK.B');
});

test('investment UI has complete Chinese and English copy', () => {
  assert.deepEqual(Object.keys(investmentEn).sort(), Object.keys(investmentZh).sort());
});

test('six-digit fund-code fallback survives an empty catalogue without inventing stock identities', () => {
  assert.equal(fundCodeFallback([], '161725', true, false)[0].type, 'fund');
  assert.deepEqual(fundCodeFallback([], '600519', false, false), []);
  assert.deepEqual(fundCodeFallback([], '12', true, false), []);
  assert.deepEqual(fundCodeFallback([], '161725', true, true), []);
  const known = [{ code: '161725', type: 'fund', name: 'known' }];
  assert.deepEqual(fundCodeFallback(known, '161725', true, false), known);
});

test('watchlist group choice keeps the current group, otherwise the default group', () => {
  const groups = [{ id: 9, name: '长期关注', is_default: false }, { id: 61, name: '默认', is_default: true }];
  assert.equal(preferredWatchlistGroup(groups, 9), 9);
  assert.equal(preferredWatchlistGroup(groups, '61'), '61');
  assert.equal(preferredWatchlistGroup(groups, ''), 61);
  assert.equal(preferredWatchlistGroup(groups, 404), 61);
  assert.equal(preferredWatchlistGroup([{ id: 3, name: '只有这个', is_default: false }], null), 3);
  assert.equal(preferredWatchlistGroup([], 9), '');
  assert.equal(preferredWatchlistGroup(null, 9), '');
});
