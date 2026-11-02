import assert from 'node:assert/strict';
import test from 'node:test';

import { instrumentQueryMarket } from './api.js';

test('instrumentQueryMarket normalizes A-share and ETF venue markets to CN', () => {
  assert.equal(instrumentQueryMarket({ type: 'stock', symbol: '600519', market: 'SH' }), 'CN');
  assert.equal(instrumentQueryMarket({ type: 'etf', symbol: '510300', market: 'SZ' }), 'CN');
  assert.equal(instrumentQueryMarket({ type: 'fund', symbol: '510300', market: 'SH', exchange: 'SH' }), 'CN');
  assert.equal(instrumentQueryMarket({ type: 'hk', symbol: '00700', market: 'HK' }), 'HK');
  assert.equal(instrumentQueryMarket({ type: 'us', symbol: 'AAPL', market: 'US' }), 'US');
});
