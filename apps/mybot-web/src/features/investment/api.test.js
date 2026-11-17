import assert from 'node:assert/strict';
import test from 'node:test';

import { instrumentQueryMarket, loadQuotes } from './api.js';

test('instrumentQueryMarket normalizes A-share and ETF venue markets to CN', () => {
  assert.equal(instrumentQueryMarket({ type: 'stock', symbol: '600519', market: 'SH' }), 'CN');
  assert.equal(instrumentQueryMarket({ type: 'etf', symbol: '510300', market: 'SZ' }), 'CN');
  assert.equal(instrumentQueryMarket({ type: 'fund', symbol: '510300', market: 'SH', exchange: 'SH' }), 'CN');
  assert.equal(instrumentQueryMarket({ type: 'hk', symbol: '00700', market: 'HK' }), 'HK');
  assert.equal(instrumentQueryMarket({ type: 'us', symbol: 'AAPL', market: 'US' }), 'US');
});

test('loadQuotes merges stock quotes with fund NAV and keeps OTC funds off realtime rows', async () => {
  const items = [
    { id: 1, symbol: '600519', type: 'stock', exchange: 'XSHG' },
    { id: 2, symbol: '588200', type: 'fund', exchange: 'XSHG' },
    { id: 3, symbol: '005827', type: 'fund', exchange: 'OF' },
  ];
  const api = {
    quotes: async () => ({ items: [{ id: 1, price: 1445.5, change_pct: -0.58 }, { id: 2, price: 0.71, change_pct: 1.2 }, { id: 3, price: 9.9, change_pct: 7 }] }),
    funds: async () => ({ items: [] }),
    instrument: async () => { throw new Error('not used'); },
  };
  const result = await loadQuotes(7, undefined, items, api);
  assert.equal(result.error, null);
  assert.equal(result.quotes[1].price, 1445.5);
  assert.equal(result.quotes[2].change_pct, 1.2);
  assert.equal(result.quotes[3], undefined);

  api.funds = async () => ({ items: [{ id: 3, nav: 1.8123, change_pct: 0.42 }] });
  assert.equal((await loadQuotes(7, undefined, items, api)).quotes[3].change_pct, 0.42);
});

test('loadQuotes keeps successful rows and reports a failed source', async () => {
  const failure = new Error('请求失败 (500)');
  const api = {
    quotes: async () => ({ items: [{ id: 1, price: 10 }] }),
    funds: async () => { throw failure; },
    instrument: async () => ({}),
  };
  const result = await loadQuotes(1, undefined, [{ id: 1, type: 'stock' }], api);
  assert.equal(result.quotes[1].price, 10);
  assert.equal(result.error, failure);
  assert.deepEqual((await loadQuotes(1, undefined, [], { ...api, quotes: async () => null, funds: async () => ({}) })).quotes, {});
});
