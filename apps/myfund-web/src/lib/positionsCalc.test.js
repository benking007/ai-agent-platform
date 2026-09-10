import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import {
  computeHoldingMetrics,
  computeSummary,
  deriveSavePayload,
  impliedCostPrice,
  latestQuoteTime,
  matchSearchItem,
  toNumber,
} from './positionsCalc.js';

describe('positionsCalc §9', () => {
  it('parses finite numbers and rejects junk', () => {
    assert.equal(toNumber('12.5'), 12.5);
    assert.equal(toNumber(''), null);
    assert.equal(toNumber('abc'), null);
  });

  it('computes stock market value / pnl / today pnl', () => {
    const metrics = computeHoldingMetrics(
      { asset_type: 'stock', quantity: '2', cost_amount: '20', cost_price: '10', currency: 'CNY' },
      { price: '12', prev_close: '11', change_pct: '9.09' },
    );
    assert.equal(metrics.quoted, true);
    assert.equal(metrics.marketValue, 24);
    assert.equal(metrics.pnl, 4);
    assert.equal(metrics.pnlRate, 0.2);
    assert.equal(metrics.todayPnl, 2);
  });

  it('values funds by latest NAV and excludes today pnl', () => {
    const metrics = computeHoldingMetrics(
      { asset_type: 'fund', quantity: '10', cost_amount: '10', currency: 'CNY' },
      { price: '1.2', nav_date: '2026-09-09', change_pct: '1.2', prev_close: '1.18' },
    );
    assert.equal(metrics.quoted, true);
    assert.equal(metrics.marketValue, 12);
    assert.equal(metrics.pnl, 2);
    assert.equal(metrics.todayPnl, null);
    assert.equal(metrics.changePct, null);
    assert.equal(metrics.navDate, '2026-09-09');
  });

  it('skips gold from quoted metrics', () => {
    const metrics = computeHoldingMetrics(
      { asset_type: 'gold', quantity: '10', cost_amount: '10', currency: 'CNY' },
      { price: '500' },
    );
    assert.equal(metrics.quoted, false);
    assert.equal(metrics.marketValue, null);
  });

  it('converts USD/HKD into total CNY and flags missing fx', () => {
    const rows = [
      computeHoldingMetrics(
        { asset_type: 'stock', quantity: '1', cost_amount: '10', currency: 'CNY' },
        { price: '12', prev_close: '11' },
      ),
      computeHoldingMetrics(
        { asset_type: 'us', quantity: '2', cost_amount: '20', currency: 'USD' },
        { price: '15', prev_close: '14' },
      ),
    ];
    const ok = computeSummary(rows, { USDCNY: '7', HKDCNY: '0.9' });
    assert.equal(ok.byCurrency.CNY, 12);
    assert.equal(ok.byCurrency.USD, 30);
    assert.equal(ok.totalCny, 12 + 210);
    assert.equal(ok.fxMissing, false);

    const missing = computeSummary(rows, { USDCNY: null, HKDCNY: null });
    assert.equal(missing.fxMissing, true);
    assert.equal(missing.totalCny, null);
  });

  it('includes fund NAV in totals but not today pnl', () => {
    const rows = [
      computeHoldingMetrics(
        { asset_type: 'stock', quantity: '1', cost_amount: '10', currency: 'CNY' },
        { price: '12', prev_close: '11' },
      ),
      computeHoldingMetrics(
        { asset_type: 'fund', quantity: '10', cost_amount: '10', currency: 'CNY' },
        { price: '1.5', nav_date: '2026-09-09' },
      ),
    ];
    const summary = computeSummary(rows, { USDCNY: '7', HKDCNY: '0.9' });
    assert.equal(summary.byCurrency.CNY, 27);
    assert.equal(summary.totalCny, 27);
    assert.equal(summary.totalPnlCny, 7);
    assert.equal(summary.todayPnlCny, 1);
  });

  it('derives cost_amount without implicit 1 share when qty empty', () => {
    const implied = deriveSavePayload({
      assetType: 'stock',
      symbol: '600519',
      name: '贵州茅台',
      marketValue: '2000',
      profit: '200',
    });
    assert.equal(implied.ok, true);
    assert.equal(implied.payload.quantity, undefined);
    assert.equal(implied.payload.cost_amount, '1800');
    assert.equal(impliedCostPrice('2000', '200', '10'), 180);
    assert.equal(impliedCostPrice('2000', '200', ''), null);

    const fund = deriveSavePayload({
      assetType: 'fund',
      symbol: '000001',
      name: '华夏成长',
      marketValue: '1000',
      profit: '80',
      quantity: '500',
    });
    assert.equal(fund.ok, true);
    assert.equal(fund.payload.quantity, '500');
    assert.equal(fund.payload.cost_amount, '920');
  });

  it('requires symbol / market value / profit', () => {
    assert.equal(deriveSavePayload({ assetType: 'stock', marketValue: '1', profit: '0' }).errorKey, 'positions.errorSymbol');
    assert.equal(deriveSavePayload({ assetType: 'stock', symbol: '600519', profit: '0' }).errorKey, 'positions.errorMarketValue');
  });

  it('picks the latest quote_time and filters search rows', () => {
    assert.equal(
      latestQuoteTime({
        a: { quote_time: '2026-09-10T10:00:01' },
        b: { quote_time: '2026-09-10T10:00:09' },
      }),
      '2026-09-10T10:00:09',
    );
    assert.equal(matchSearchItem({ type: 'hk', market: 'HK' }, 'hk'), true);
    assert.equal(matchSearchItem({ type: 'stock', market: 'CN' }, 'us'), false);
    assert.equal(matchSearchItem({ type: 'fund' }, 'fund'), true);
    assert.equal(matchSearchItem({ type: 'stock', market: 'CN' }, 'fund'), false);
  });
});
