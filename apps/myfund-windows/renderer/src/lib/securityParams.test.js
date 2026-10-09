import test from 'node:test';
import assert from 'node:assert/strict';
import {
  addSecurityCodes, collectSecurityCodes, formatSecurityOption, inferMarketFromCode,
  inferMarketFromSymbols, isAutoMarketParam, isMultiSecurityParam, isSecurityParam,
  linkedMarketUpdate, nextMarketValue, normalizeSearchItems, parseSecurityCodes,
  removeSecurityCode, resolveSecurityCode, searchSecurities,
} from './securityParams.js';

test('inferMarketFromCode maps suffixes and letter tickers', () => {
  assert.equal(inferMarketFromCode('600519.SH'), 'A');
  assert.equal(inferMarketFromCode('000001.SZ'), 'A');
  assert.equal(inferMarketFromCode('830799.BJ'), 'A');
  assert.equal(inferMarketFromCode('00700.HK'), 'HK');
  assert.equal(inferMarketFromCode('AAPL'), 'US');
  assert.equal(inferMarketFromCode('tsla'), 'US');
  assert.equal(inferMarketFromCode('AAPL.US'), 'US');
  assert.equal(inferMarketFromCode('sh600519'), 'A');
  assert.equal(inferMarketFromCode('HK00700'), 'HK');
  assert.equal(inferMarketFromCode('600519'), '');
  assert.equal(inferMarketFromCode(''), '');
  assert.equal(inferMarketFromCode(null), '');
});

test('inferMarketFromSymbols uses the last inferable code', () => {
  assert.equal(inferMarketFromSymbols(['AAPL', '600519.SH']), 'A');
  assert.equal(inferMarketFromSymbols('600519.SH,00700.HK'), 'HK');
  assert.equal(inferMarketFromSymbols('600519, unknown'), '');
  assert.equal(inferMarketFromSymbols([]), '');
});

test('formatSecurityOption and normalizeSearchItems assemble 名称 · 规范代码 · 市场', () => {
  const item = { symbol: '600519', ts_code: '600519.SH', name: '贵州茅台', market: 'A', type: 'stock' };
  assert.equal(formatSecurityOption(item), '贵州茅台 · 600519.SH · A');
  assert.equal(formatSecurityOption({ name: 'Apple', ts_code: 'AAPL' }), 'Apple · AAPL');
  assert.deepEqual(normalizeSearchItems({
    q: '茅台',
    source: 'fin',
    items: [item, { name: 'skip-me' }, null],
    count: 1,
  }), [item]);
  assert.equal(normalizeSearchItems({ items: [{ symbol: '000001.SZ', name: '平安银行' }] })[0].ts_code, '000001.SZ');
  assert.equal(normalizeSearchItems({ items: [{ symbol: '000001.SZ', name: '平安银行' }] })[0].market, 'A');
  assert.deepEqual(normalizeSearchItems(null), []);
});

test('array add/remove keeps unique codes and supports comma paste', () => {
  assert.deepEqual(parseSecurityCodes('600519.SH, 000001.SZ'), ['600519.SH', '000001.SZ']);
  assert.deepEqual(parseSecurityCodes(['00700.HK', '']), ['00700.HK']);
  assert.deepEqual(addSecurityCodes('600519.SH', '000001.SZ'), ['600519.SH', '000001.SZ']);
  assert.deepEqual(addSecurityCodes(['600519.SH'], '600519.SH,00700.HK'), ['600519.SH', '00700.HK']);
  assert.deepEqual(addSecurityCodes(['A'], 'A,B', { unique: false }), ['A', 'A', 'B']);
  assert.deepEqual(removeSecurityCode(['600519.SH', '000001.SZ'], '600519.SH'), ['000001.SZ']);
  assert.deepEqual(removeSecurityCode('600519.SH,000001.SZ', '000001.SZ'), ['600519.SH']);
  assert.equal(resolveSecurityCode({ ts_code: '600519.SH', symbol: '600519' }), '600519.SH');
  assert.equal(resolveSecurityCode({ symbol: 'AAPL' }), 'AAPL');
});

test('manual override wins over inferred market', () => {
  assert.equal(nextMarketValue({ inferred: 'A', current: 'HK', manual: true }), 'HK');
  assert.equal(nextMarketValue({ inferred: 'A', current: 'HK', manual: false }), 'A');
  assert.equal(nextMarketValue({ inferred: '', current: 'US', manual: false }), 'US');
  const declared = [
    { name: 'symbol', type: 'string', format: 'security' },
    { name: 'market', type: 'enum', autoFrom: 'symbol', enum: ['A', 'HK', 'US'] },
  ];
  const auto = linkedMarketUpdate({
    form: { symbol: '600519.SH', market: 'HK' }, declared, changedName: 'symbol', manual: false,
  });
  assert.equal(auto.market, 'A');
  const kept = linkedMarketUpdate({
    form: { symbol: '600519.SH', market: 'HK' }, declared, changedName: 'symbol', manual: true,
  });
  assert.equal(kept.market, 'HK');
  const daysOnly = linkedMarketUpdate({
    form: { symbol: '600519.SH', market: 'HK', days: 20 }, declared, changedName: 'days', manual: false,
  });
  assert.equal(daysOnly.market, 'A');
});

test('dual-insurance detects security / market specs by format or name', () => {
  assert.equal(isSecurityParam({ name: 'foo', format: 'security' }), true);
  assert.equal(isSecurityParam({ name: 'ts_code', type: 'string' }), true);
  assert.equal(isSecurityParam({ name: 'stock_code' }), true);
  assert.equal(isSecurityParam({ name: 'days', type: 'number' }), false);
  assert.equal(isMultiSecurityParam({ name: 'symbols', type: 'string' }), true);
  assert.equal(isMultiSecurityParam({ name: 'symbol', type: 'array' }), true);
  assert.equal(isMultiSecurityParam({ name: 'symbol', type: 'string' }), false);
  assert.equal(isAutoMarketParam({ name: 'venue', autoFrom: 'symbol' }), true);
  assert.equal(isAutoMarketParam({ name: 'market', type: 'enum' }), true);
  assert.equal(isAutoMarketParam({ name: 'days' }), false);
  assert.deepEqual(collectSecurityCodes({ symbol: 'AAPL', codes: '600519.SH' }, [
    { name: 'symbol' }, { name: 'codes' }, { name: 'days' },
  ]), ['AAPL', '600519.SH']);
});

test('searchSecurities normalizes payload and swallows fetch errors', async () => {
  const payload = {
    q: '茅台',
    source: 'fin',
    items: [{ symbol: '600519', ts_code: '600519.SH', name: '贵州茅台', market: 'A', type: 'stock' }],
    count: 1,
  };
  assert.deepEqual(await searchSecurities('茅台', 8, async () => payload), payload);
  assert.deepEqual(await searchSecurities('  '), { q: '', source: '', items: [], count: 0 });
  assert.deepEqual(await searchSecurities('none', 5, async () => { throw new Error('network'); }), {
    q: 'none', source: '', items: [], count: 0,
  });
  const empty = await searchSecurities('zzz', 5, async () => ({ q: 'zzz', items: [], count: 0 }));
  assert.equal(empty.items.length, 0);
  assert.equal(formatSecurityOption(empty.items[0]), '');
});

test('London gold and silver retain GLOBAL market in search selections', () => {
  for (const code of ['XAUUSD', 'XAGUSD']) {
    assert.equal(inferMarketFromCode(code), 'GLOBAL');
    assert.equal(resolveSecurityCode({ symbol: code, ts_code: code, type: 'metal', market: 'GLOBAL' }), code);
  }
});
