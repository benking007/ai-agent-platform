import assert from 'node:assert/strict';
import test from 'node:test';
import { applyLiveCandle, chartBars, chartScale, chartSegments, dedupeFinancialRows, defaultResearch, detailQuestion, displayDate, formatBenchmark, formatHoldingPeriod, formatMetricStamp, formatQuoteTime, formatScale, fundTypeLabel, inferEffectiveMarket, instrumentTarget, marketTimezone, metricValue, peersHeading, researchBoundary, selectResearchMetrics, seriesStyle } from './instrumentDetail.js';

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
test('dividend period TTM is never rewritten into a stray TM token', () => {
  assert.equal(displayDate('TTM'), 'TTM');
  assert.equal(displayDate('TM'), 'TTM');
  assert.equal(formatMetricStamp({ key: 'dividend_yield', period: 'TTM', as_of: '2026-11-02' }), 'TTM');
  assert.equal(displayDate('20120528'), '2012-05-28');
  assert.equal(displayDate('2026-11-02T15:30:00'), '2026-11-02 15:30:00');
});
test('bank copy stays quiet once the four disclosed ratios are present', () => {
  const ready = (key, value) => ({ key, value, available: true });
  const full = ['nim', 'npl_ratio', 'provision_coverage', 'cet1'].map((key) => ready(key, 1));
  assert.match(researchBoundary('bank', full, 'zh'), /已按披露日期列出/);
  assert.match(researchBoundary('bank', full.slice(0, 2), 'zh'), /还有缺项/);
  assert.match(researchBoundary('bank', [], 'zh'), /需要补充/);
  assert.match(researchBoundary('quality', full, 'en'), /Leverage can lift ROE/);
});
test('fund facts use Chinese labels, index names, scale units and quarter-end dates', () => {
  assert.equal(fundTypeLabel('non_stock'), '非股票型');
  assert.equal(fundTypeLabel('non_stock', 'en'), 'Non-equity');
  assert.equal(fundTypeLabel('指数型'), '指数型');
  assert.equal(formatBenchmark('000300.SH'), '沪深300（000300.SH）');
  assert.equal(formatBenchmark('沪深300（000300.SH）'), '沪深300（000300.SH）');
  assert.equal(formatScale(104.24), '104.24 亿元');
  assert.equal(formatScale('104.24 亿元'), '104.24 亿元');
  assert.equal(formatHoldingPeriod('2026Q3'), '2026-09-30');
  assert.equal(formatHoldingPeriod('2026-09-30'), '2026-09-30');
});
test('live session candle follows the listing date and stock series prefer OHLC', () => {
  const history = [{ date: '2026-11-01', value: 10, open: 9, high: 11, low: 8, close: 10 }];
  const appended = applyLiveCandle(history, { available: true, price: 12, open: 0, high: 13, low: 11, as_of: '2026-11-03T04:00:00+08:00' }, 'US');
  assert.equal(appended.at(-1).date, '2026-11-02');
  assert.equal(appended.at(-1).open, 12);
  assert.equal(appended.at(-1).live, true);
  const updated = applyLiveCandle(
    [{ date: '2026-11-02', value: 10, open: 9, high: 11, low: 8, close: 10 }],
    { available: true, price: 12, open: 0, high: 13, low: 7, as_of: '2026-11-03T04:00:00+08:00' },
    'US',
  );
  assert.equal(updated.at(-1).open, 9);
  assert.equal(updated.at(-1).high, 13);
  assert.equal(updated.at(-1).low, 7);
  assert.equal(updated.at(-1).close, 12);
  const bars = chartBars(updated);
  assert.equal(seriesStyle({ style: 'candle', basis: 'unadjusted' }, bars), 'candle');
  assert.equal(seriesStyle({ basis: 'unit_nav', style: 'line' }, bars), 'line');
  assert.equal(seriesStyle({ style: 'line', basis: 'adjusted' }, chartBars([{ date: '2026-11-01', value: 10 }, { date: '2026-11-02', value: 11 }])), 'line');
});
test('chart scale covers the latest print and a long hole is not one line', () => {
  const nav = [
    { date: '2026-06-01', open: 3.4, high: 3.5, low: 3.3032, close: 3.4 },
    { date: '2026-08-01', open: 4.2, high: 4.4683, low: 4.1, close: 4.3 },
    { date: '2026-11-02', open: 2.9, high: 2.95, low: 2.88, close: 2.8898 },
  ];
  const scale = chartScale(chartBars(nav), [2.8898]);
  assert.ok(scale.yMin < 2.8898 && scale.yMax > 4.4683);
  assert.equal(scale.height, 312);
  assert.equal(scale.bottom, 214);
  assert.ok(236 > scale.bottom && scale.height - 236 >= 70);
  for (const price of [2.8898, 2.88, 4.4683]) {
    assert.ok(scale.yOf(price) > scale.top && scale.yOf(price) < scale.bottom);
  }
  assert.equal(chartSegments(chartBars(nav)).length, 3);
  const stock = chartScale(chartBars([
    { date: '2025-11-03', open: 230, high: 240, low: 228, close: 235 },
    { date: '2026-11-02', open: 342.67, high: 343.78, low: 339.61, close: 340.68 },
  ]));
  assert.ok(stock.yMin < 228 && stock.yMax > 343.78);
  assert.ok(stock.yOf(340.68) > stock.top && stock.yOf(340.68) < stock.bottom);
  assert.equal(chartSegments(chartBars([
    { date: '2026-11-01', close: 10 },
    { date: '2026-11-04', close: 9 },
  ])).length, 1);
  assert.deepEqual(peersHeading('zh'), { title: '行业里估值偏高或偏低的例子', eyebrow: '估值样本' });
  assert.equal(peersHeading('en').eyebrow, 'VALUATION SAMPLES');
});
test('duplicate financial periods collapse before display', () => {
  const rows = dedupeFinancialRows([{ key: 'revenue', values: [{ period: '20260930', value: 1 }, { period: '2026-09-30', value: 2 }, { period: '20260630', value: 3 }] }]);
  assert.deepEqual(rows[0].values.map((item) => item.value), [1, 3]);
});
test('descending history sorts ascending before appending or merging live session candle', () => {
  const descending = [
    { date: '2026-12-07', value: '350', open: '349', high: '352', low: '348' },
    { date: '2026-06-09', value: '304', open: '300', high: '306', low: '298' },
    { date: '2025-12-09', value: '277', open: '275', high: '280', low: '274' },
  ];
  const appended = chartBars(applyLiveCandle(
    descending,
    { available: true, price: 354.05, open: 350.63, high: 354.70, low: 348.16, as_of: '2026-12-09T04:00:00+08:00' },
    'US',
  ));
  assert.deepEqual(appended.map((bar) => bar.date), ['2025-12-09', '2026-06-09', '2026-12-07', '2026-12-08']);
  assert.equal(appended.at(-1).live, true);
  assert.equal(appended.at(-1).close, 354.05);

  const merged = chartBars(applyLiveCandle(
    descending,
    { available: true, price: 355, open: 350, high: 356, low: 347, as_of: '2026-12-08T04:00:00+08:00' },
    'US',
  ));
  assert.deepEqual(merged.map((bar) => bar.date), ['2025-12-09', '2026-06-09', '2026-12-07']);
  assert.equal(merged.at(-1).close, 355);
  assert.equal(merged.at(-1).high, 356);
  assert.equal(merged.at(-1).low, 347);
  assert.equal(merged.at(-1).live, true);

  const direct = chartBars([
    { date: '20261209', close: 508, open: 500, high: 512, low: 498 },
    { date: '20260608', close: 420, open: 418, high: 425, low: 415 },
    { date: '2026-12-09', close: 510, open: 500, high: 515, low: 498 },
  ]);
  assert.deepEqual(direct.map((bar) => bar.date), ['2026-06-08', '2026-12-09']);
  assert.equal(direct.at(-1).close, 510);
});
test('quote timestamps render in Beijing time with no raw Z suffix and correct market sessions', () => {
  assert.equal(displayDate('2026-12-09T07:00:00.000000Z'), '2026-12-09 15:00:00');
  assert.equal(displayDate('2026-12-10T05:23:39.500823Z'), '2026-12-10 13:23:39');
  assert.equal(displayDate('20261209'), '2026-12-09');
  assert.equal(displayDate('2026-12-09 15:00:00'), '2026-12-09 15:00:00');

  // 详版跨时区市场附带北京时间标注，本土市场不重复标注
  assert.equal(formatQuoteTime('2026-12-09T07:00:00.000000Z', { market: 'CN', language: 'zh' }), '2026-12-09 15:00:00');
  assert.equal(formatQuoteTime('2026-12-09T20:59:59.000000Z', { market: 'US', language: 'zh' }), '2026-12-10 04:59:59 北京时间');
  assert.equal(formatQuoteTime('2026-12-09T20:59:59.000000Z', { market: 'GLOBAL', language: 'en' }), '2026-12-10 04:59:59 Beijing');

  // 自选列表简洁版：实时显示 MM-DD HH:MM（北京时间），历史日线显示 YYYY-MM-DD
  assert.equal(formatQuoteTime('2026-12-09T07:00:00.000000Z', { compact: true }), '12-09 15:00');
  assert.equal(formatQuoteTime('2026-12-10T05:23:39.500823Z', { compact: true }), '12-10 13:23');
  assert.equal(formatQuoteTime('20261209', { compact: true }), '2026-12-09');
  assert.equal(formatQuoteTime('2026-12-09', { compact: true }), '2026-12-09');

  // 缺 market 字段时仍能推断 GLOBAL / US / HK / CN
  assert.equal(inferEffectiveMarket({ type: 'metal', symbol: 'XAUUSD' }), 'GLOBAL');
  assert.equal(inferEffectiveMarket({ type: 'metal', symbol: 'AUTD' }), 'CN');
  assert.equal(inferEffectiveMarket({ type: 'us', symbol: 'AAPL' }), 'US');
  assert.equal(inferEffectiveMarket({ type: 'hk', symbol: '00700' }), 'HK');
  assert.equal(marketTimezone('GLOBAL'), 'America/New_York');
  assert.equal(marketTimezone('HK'), 'Asia/Hong_Kong');

  // GLOBAL 国际金在北京凌晨 04:30（纽约 15:30）归入纽约前一日 K 线
  const goldBars = chartBars(applyLiveCandle(
    [{ date: '2026-12-08', value: 2640, open: 2635, high: 2650, low: 2630 }],
    { available: true, price: 2680, open: 2655, high: 2688, low: 2650, as_of: '2026-12-09T20:30:00.000000Z' },
    'GLOBAL',
  ));
  assert.deepEqual(goldBars.map((bar) => bar.date), ['2026-12-08', '2026-12-09']);
});
