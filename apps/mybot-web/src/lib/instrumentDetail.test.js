import assert from 'node:assert/strict';
import test from 'node:test';
import { defaultResearch, detailQuestion, instrumentTarget, metricValue, selectResearchMetrics } from './instrumentDetail.js';

test('instrument targets keep share classes, listing identity and canonical asset kinds', () => {
  assert.deepEqual(instrumentTarget({ code: 'BRK.B', type: 'us' }), { symbol: 'BRK.B', type: 'us', market: '', exchange: '', name: '' });
  assert.equal(instrumentTarget({ symbol: '000001', type: 'fund' }).type, 'fund');
  assert.equal(instrumentTarget({ symbol: 'XAUUSD', type: 'metal' }).type, 'metal');
  assert.equal(instrumentTarget({ symbol: 'AAPL', type: 'command' }), null);
});
test('missing data and zero are distinct, NAV retains four decimals', () => {
  for (const value of [null, undefined, false, NaN, '', Infinity]) assert.equal(metricValue({ value }), '—');
  assert.equal(metricValue({ value: 0, unit: '%' }), '0%');
  assert.equal(metricValue({ value: 1.2345, decimals: 4 }), '1.2345');
  assert.equal(metricValue({ value: 123, available: false }), '—');
  assert.equal(metricValue({ value: 2e9, unit: 'currency' }, 'en'), '2B');
});
test('valuation multiples use plain-language units in both locales and preserve missing values', () => {
  assert.equal(metricValue({ value: 7.5, unit: 'x' }, 'zh'), '7.5倍');
  assert.equal(metricValue({ value: 7.5, unit: 'x' }, 'en'), '7.5 times');
  assert.equal(metricValue({ value: 0, unit: 'x' }, 'zh'), '0倍');
  assert.equal(metricValue({ value: null, unit: 'x' }, 'zh'), '—');
  assert.equal(metricValue({ value: 0.96, unit: 'x', available: false }, 'en'), '—');
});
test('framework recommendation does not confuse all financial firms with banks or missing PE with loss', () => {
  assert.equal(defaultResearch({ industry: '银行' }), 'bank');
  assert.equal(defaultResearch({ industry: 'Regional Banks' }), 'bank');
  assert.equal(defaultResearch({ industry: '保险' }), 'quality');
  assert.equal(defaultResearch({ profile: { cycle: '衰退期' }, profitability: 'unknown' }), 'quality');
  assert.equal(defaultResearch({ profitability: 'loss' }), 'unprofitable');
});
test('forward PE keeps explicit years and selects the nearest available year', () => {
  const result = selectResearchMetrics([{ key: 'forward_pe', period: '2028E', value: 10, available: true }, { key: 'forward_pe', period: '2027E', value: 20, available: true }, { key: 'forward_pe', value: 12, available: true }], 'growth');
  assert.equal(result[0].period, '2027E');
  assert.equal(result[1].available, false);
  assert.equal(selectResearchMetrics([], 'bank')[0].key, 'pb');
});
test('bot research request names the actual instrument and chosen framework in the selected language', () => {
  assert.match(detailQuestion({ symbol: '600036', name: '招商银行' }, 'bank', 'zh'), /招商银行.*600036.*银行价值/);
  assert.match(detailQuestion({ symbol: 'XAUUSD' }, null, 'en'), /XAUUSD.*sources and reporting dates/);
  assert.doesNotMatch(detailQuestion({ symbol: 'AAPL' }, 'quality', 'en'), /质量/);
});
