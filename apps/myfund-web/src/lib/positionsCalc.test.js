import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import {
  computeHoldingMetrics,
  computeSummary,
  computeTabSummary,
  deriveSavePayload,
  estimatedGoldMarketValue,
  formatBeijingClock,
  holdingOpenDate,
  impliedCostPrice,
  latestQuoteTime,
  marketTimezoneForHolding,
  marketYmd,
  matchSearchItem,
  parseQuoteTimeMs,
  shanghaiYmd,
  toNumber,
} from './positionsCalc.js';

function ymdOffset(days) {
  const d = new Date();
  d.setTime(d.getTime() + days * 24 * 60 * 60 * 1000);
  return shanghaiYmd(d);
}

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

  it('values funds by latest NAV and exposes list today pnl', () => {
    const metrics = computeHoldingMetrics(
      { asset_type: 'fund', quantity: '10', cost_amount: '10', currency: 'CNY' },
      { price: '1.2', nav_date: '2026-09-09', change_pct: '1.2', prev_close: '1.18' },
    );
    assert.equal(metrics.quoted, true);
    assert.equal(metrics.assetType, 'fund');
    assert.equal(metrics.marketValue, 12);
    assert.equal(metrics.pnl, 2);
    assert.ok(Math.abs(metrics.todayPnl - 10 * (1.2 - 1.18)) < 1e-10);
    assert.equal(metrics.changePct, 1.2);
    assert.equal(metrics.navDate, '2026-09-09');
    assert.equal(metrics.estimatePnl, null);
    assert.equal(metrics.estimateNav, null);
    assert.equal(metrics.estimateChangePct, null);
  });

  it('uses accum nav for overnight fund today pnl on ex-dividend drop', () => {
    const metrics = computeHoldingMetrics(
      { asset_type: 'fund', quantity: '1000', cost_amount: '1500', currency: 'CNY' },
      {
        price: '1.45',
        prev_close: '1.55',
        accum_nav: '2.10',
        previous_accum: '2.05',
        nav_date: '2026-09-22',
      },
    );
    assert.equal(metrics.marketValue, 1450);
    assert.ok(Math.abs(metrics.todayPnl - 50) < 1e-10);
  });

  it('maps naive UTC created_at to Asia/Shanghai open date', () => {
    assert.equal(holdingOpenDate({ created_at: '2026-09-21 16:30:00' }), '2026-09-22');
    assert.equal(holdingOpenDate({ buy_date: '2026-01-01', created_at: '2026-09-21 16:30:00' }), '2026-01-01');
  });

  it('computes fund estimate pnl from estimate_nav and prev_close', () => {
    const metrics = computeHoldingMetrics(
      { asset_type: 'fund', quantity: '10', cost_amount: '10', currency: 'CNY' },
      {
        price: '1.2',
        nav_date: '2026-09-09',
        prev_close: '1.18',
        estimate_nav: '1.21',
        estimate_change_pct: '0.85',
      },
    );
    assert.equal(metrics.estimateNav, 1.21);
    assert.equal(metrics.estimateChangePct, 0.85);
    assert.ok(Math.abs(metrics.estimatePnl - 10 * (1.21 - 1.18)) < 1e-10);
    assert.ok(Math.abs(metrics.todayPnl - 10 * (1.2 - 1.18)) < 1e-10);
  });

  it('uses cost nav as fund today pnl baseline when buy_date is today', () => {
    const metrics = computeHoldingMetrics(
      {
        asset_type: 'fund',
        quantity: '10',
        cost_price: '1.0',
        cost_amount: '10',
        currency: 'CNY',
        buy_date: ymdOffset(0),
      },
      { price: '1.2', prev_close: '1.18', change_pct: '1.2' },
    );
    assert.ok(Math.abs(metrics.todayPnl - 2) < 1e-10);
    assert.ok(Math.abs(metrics.todayPnlRate - 0.2) < 1e-10);
  });

  it('uses prev nav as fund today pnl baseline when buy_date is yesterday', () => {
    const metrics = computeHoldingMetrics(
      {
        asset_type: 'fund',
        quantity: '10',
        cost_price: '1.0',
        cost_amount: '10',
        currency: 'CNY',
        buy_date: ymdOffset(-1),
      },
      { price: '1.2', prev_close: '1.18' },
    );
    assert.ok(Math.abs(metrics.todayPnl - 10 * (1.2 - 1.18)) < 1e-10);
  });

  it('returns null fund today pnl overnight when prev nav is missing', () => {
    const metrics = computeHoldingMetrics(
      {
        asset_type: 'fund',
        quantity: '10',
        cost_amount: '10',
        currency: 'CNY',
        buy_date: ymdOffset(-1),
      },
      { price: '1.2', nav_date: '2026-09-09' },
    );
    assert.equal(metrics.todayPnl, null);
  });

  it('returns null fund estimate pnl when estimate_nav is missing', () => {
    const metrics = computeHoldingMetrics(
      { asset_type: 'fund', quantity: '10', cost_amount: '10', currency: 'CNY' },
      { price: '1.2', nav_date: '2026-09-09', prev_close: '1.18' },
    );
    assert.equal(metrics.estimateNav, null);
    assert.equal(metrics.estimatePnl, null);
  });

  it('returns null fund estimate pnl when prev_close is missing', () => {
    const metrics = computeHoldingMetrics(
      { asset_type: 'fund', quantity: '10', cost_amount: '10', currency: 'CNY' },
      { price: '1.2', nav_date: '2026-09-09', estimate_nav: '1.21' },
    );
    assert.equal(metrics.estimateNav, 1.21);
    assert.equal(metrics.estimatePnl, null);
  });

  it('values gold like stocks and uses open-date today pnl', () => {
    const openedToday = computeHoldingMetrics(
      {
        asset_type: 'gold',
        gold_sub_type: 'physical',
        quantity: '10',
        cost_price: '500',
        cost_amount: '5000',
        currency: 'CNY',
        buy_date: ymdOffset(0),
      },
      { price: '520', prev_close: '510' },
    );
    assert.equal(openedToday.quoted, true);
    assert.equal(openedToday.marketValue, 5200);
    assert.equal(openedToday.pnl, 200);
    assert.equal(openedToday.todayPnl, 200);

    const overnight = computeHoldingMetrics(
      {
        asset_type: 'gold',
        gold_sub_type: 'accumulated',
        quantity: '8',
        cost_price: '480',
        currency: 'CNY',
        buy_date: ymdOffset(-1),
      },
      { price: '500', prev_close: '490' },
    );
    assert.equal(overnight.todayPnl, 80);

    const missingPrev = computeHoldingMetrics(
      {
        asset_type: 'gold',
        gold_sub_type: 'physical',
        quantity: '2',
        cost_price: '500',
        currency: 'CNY',
        buy_date: ymdOffset(-1),
      },
      { price: '520', prev_close: null },
    );
    assert.equal(missingPrev.quoted, true);
    assert.equal(missingPrev.marketValue, 1040);
    assert.equal(missingPrev.todayPnl, null);
  });

  it('gold implied last_close (null prev_close) leaves todayPnl null', () => {
    const metrics = computeHoldingMetrics(
      {
        asset_type: 'gold',
        gold_sub_type: 'physical',
        quantity: '10',
        cost_price: '800',
        currency: 'CNY',
        buy_date: ymdOffset(-1),
      },
      { price: '812.5', prev_close: null, change_pct: '1.56' },
    );
    assert.equal(metrics.quoted, true);
    assert.equal(metrics.marketValue, 8125);
    assert.equal(metrics.todayPnl, null);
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

  it('does not treat missing quotes as ¥0 total assets', () => {
    const rows = [
      computeHoldingMetrics(
        { asset_type: 'stock', quantity: '2', cost_amount: '20', currency: 'CNY' },
        {},
      ),
      computeHoldingMetrics(
        { asset_type: 'fund', quantity: '10', cost_amount: '10', currency: 'CNY' },
        null,
      ),
    ];
    assert.equal(rows[0].quoted, false);
    assert.equal(rows[0].marketValue, null);
    const summary = computeSummary(rows, { USDCNY: '7', HKDCNY: '0.9' });
    assert.equal(summary.hasQuoted, false);
    assert.equal(summary.totalCny, null);
    assert.equal(summary.totalPnlCny, null);
    assert.equal(summary.todayPnlCny, null);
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

  it('uses cost price as today pnl baseline when buy_date is today', () => {
    const metrics = computeHoldingMetrics(
      {
        asset_type: 'stock',
        quantity: '120',
        cost_price: '300.02',
        cost_amount: '36002.4',
        currency: 'CNY',
        buy_date: ymdOffset(0),
      },
      { price: '300.40', prev_close: '320.6' },
    );
    assert.ok(Math.abs(metrics.todayPnl - 120 * (300.40 - 300.02)) < 1e-8);
    assert.ok(Math.abs(metrics.todayPnlRate - (300.40 - 300.02) / 300.02) < 1e-10);
    // 今日涨跌仍是行情属性，不受建仓日口径影响。
    assert.ok(Math.abs(metrics.changePct - ((300.40 - 320.6) / 320.6) * 100) < 1e-8);
  });

  it('uses prev close as today pnl baseline when buy_date is yesterday', () => {
    const metrics = computeHoldingMetrics(
      {
        asset_type: 'stock',
        quantity: '120',
        cost_price: '300.02',
        currency: 'CNY',
        buy_date: ymdOffset(-1),
      },
      { price: '300.40', prev_close: '320.6' },
    );
    assert.ok(Math.abs(metrics.todayPnl - 120 * (300.40 - 320.6)) < 1e-8);
    assert.ok(Math.abs(metrics.todayPnlRate - (300.40 - 320.6) / 320.6) < 1e-10);
  });

  it('uses cost price when buy_date is empty and created_at is today', () => {
    const metrics = computeHoldingMetrics(
      {
        asset_type: 'stock',
        quantity: '2',
        cost_price: '10',
        currency: 'CNY',
        created_at: `${ymdOffset(0)} 10:15:00`,
      },
      { price: '12', prev_close: '11' },
    );
    assert.equal(metrics.todayPnl, 4);
    assert.equal(metrics.todayPnlRate, 0.2);
  });

  it('uses prev close when created_at is not today', () => {
    const metrics = computeHoldingMetrics(
      {
        asset_type: 'stock',
        quantity: '2',
        cost_price: '10',
        currency: 'CNY',
        created_at: `${ymdOffset(-1)} 10:15:00`,
      },
      { price: '12', prev_close: '11' },
    );
    assert.equal(metrics.todayPnl, 2);
    assert.equal(metrics.todayPnlRate, (12 - 11) / 11);
  });

  it('returns null today pnl when opened today without quantity and cost_price', () => {
    const metrics = computeHoldingMetrics(
      {
        asset_type: 'stock',
        cost_amount: '36002.4',
        currency: 'CNY',
        buy_date: ymdOffset(0),
      },
      { price: '300.40', prev_close: '320.6' },
    );
    assert.equal(metrics.todayPnl, null);
    assert.equal(metrics.todayPnlRate, null);
  });

  it('derives today pnl baseline from cost_amount when cost_price is missing', () => {
    const metrics = computeHoldingMetrics(
      {
        asset_type: 'stock',
        quantity: '2',
        cost_amount: '20',
        currency: 'CNY',
        buy_date: ymdOffset(0),
      },
      { price: '12', prev_close: '11' },
    );
    assert.equal(metrics.todayPnl, 4);
    assert.equal(metrics.todayPnlRate, 0.2);
  });

  it('rolls opened-today cost baseline into summary today pnl', () => {
    const rows = [
      computeHoldingMetrics(
        {
          asset_type: 'stock',
          quantity: '2',
          cost_price: '10',
          cost_amount: '20',
          currency: 'CNY',
          buy_date: ymdOffset(0),
        },
        { price: '12', prev_close: '11' },
      ),
      computeHoldingMetrics(
        { asset_type: 'fund', quantity: '10', cost_amount: '10', currency: 'CNY' },
        { price: '1.5', nav_date: '2026-09-09' },
      ),
    ];
    const summary = computeSummary(rows, { USDCNY: '7', HKDCNY: '0.9' });
    assert.equal(summary.todayPnlCny, 4);
  });

  it('includes gold today pnl in summary and still excludes funds', () => {
    const rows = [
      computeHoldingMetrics(
        {
          asset_type: 'gold',
          quantity: '2',
          cost_price: '500',
          cost_amount: '1000',
          currency: 'CNY',
          buy_date: ymdOffset(-1),
        },
        { price: '520', prev_close: '510' },
      ),
      computeHoldingMetrics(
        { asset_type: 'fund', quantity: '10', cost_amount: '10', currency: 'CNY' },
        { price: '1.5', nav_date: '2026-09-09' },
      ),
    ];
    const summary = computeSummary(rows, { USDCNY: '7', HKDCNY: '0.9' });
    assert.equal(summary.byCurrency.CNY, 1040 + 15);
    assert.equal(summary.todayPnlCny, 20);
  });

  it('keeps fund today pnl out of summary even when list today pnl is present', () => {
    const fund = computeHoldingMetrics(
      {
        asset_type: 'fund',
        quantity: '10',
        cost_price: '1.0',
        cost_amount: '10',
        currency: 'CNY',
        buy_date: ymdOffset(-1),
      },
      { price: '1.2', prev_close: '1.18' },
    );
    assert.ok(fund.todayPnl != null);
    const summary = computeSummary([fund], { USDCNY: '7', HKDCNY: '0.9' });
    assert.equal(summary.totalCny, 12);
    assert.equal(summary.todayPnlCny, 0);
  });

  it('aggregates tab market value and holding return in CNY', () => {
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
    const summary = computeTabSummary(rows, { USDCNY: '7', HKDCNY: '0.9' });
    assert.equal(summary.marketValueCny, 12 + 210);
    assert.equal(summary.pnlCny, 2 + 70);
    assert.ok(Math.abs(summary.pnlRate - 72 / 150) < 1e-10);
    assert.equal(summary.todayEstimatePnlCny, 0);
    assert.equal(summary.fxMissing, false);

    const missing = computeTabSummary(rows, { USDCNY: null, HKDCNY: null });
    assert.equal(missing.fxMissing, true);
    assert.equal(missing.marketValueCny, null);
    assert.equal(missing.pnlCny, null);
    assert.equal(missing.todayEstimatePnlCny, 0);
  });

  it('sums fund estimate pnl in tab summary when all rows have estimates', () => {
    const rows = [
      computeHoldingMetrics(
        { asset_type: 'fund', quantity: '10', cost_amount: '10', currency: 'CNY' },
        {
          price: '1.2',
          prev_close: '1.18',
          estimate_nav: '1.21',
          estimate_change_pct: '0.85',
        },
      ),
      computeHoldingMetrics(
        { asset_type: 'fund', quantity: '8', cost_amount: '16', currency: 'CNY' },
        {
          price: '2.0',
          prev_close: '2.00',
          estimate_nav: '2.05',
          estimate_change_pct: '2.5',
        },
      ),
    ];
    const summary = computeTabSummary(rows, { USDCNY: '7', HKDCNY: '0.9' });
    assert.ok(Math.abs(summary.todayEstimatePnlCny - (10 * (1.21 - 1.18) + 8 * (2.05 - 2.00))) < 1e-10);
  });

  it('treats missing fund estimates as zero in tab summary', () => {
    const rows = [
      computeHoldingMetrics(
        { asset_type: 'fund', quantity: '10', cost_amount: '10', currency: 'CNY' },
        { price: '1.2', prev_close: '1.18', nav_date: '2026-09-09' },
      ),
      computeHoldingMetrics(
        { asset_type: 'fund', quantity: '8', cost_amount: '16', currency: 'CNY' },
        { price: '2.0', prev_close: '1.99' },
      ),
    ];
    const summary = computeTabSummary(rows, { USDCNY: '7', HKDCNY: '0.9' });
    assert.equal(summary.todayEstimatePnlCny, 0);
  });

  it('skips partial missing fund estimates when summing tab estimate pnl', () => {
    const rows = [
      computeHoldingMetrics(
        { asset_type: 'fund', quantity: '10', cost_amount: '10', currency: 'CNY' },
        {
          price: '1.2',
          prev_close: '1.18',
          estimate_nav: '1.21',
        },
      ),
      computeHoldingMetrics(
        { asset_type: 'fund', quantity: '8', cost_amount: '16', currency: 'CNY' },
        { price: '2.0', prev_close: '1.99' },
      ),
    ];
    const summary = computeTabSummary(rows, { USDCNY: '7', HKDCNY: '0.9' });
    assert.ok(Math.abs(summary.todayEstimatePnlCny - 10 * (1.21 - 1.18)) < 1e-10);
  });

  it('derives gold payload with subtype and bank code', () => {
    const physical = deriveSavePayload({
      assetType: 'gold',
      goldSubType: 'physical',
      marketValue: '8000',
      profit: '200',
      quantity: '10',
    });
    assert.equal(physical.ok, true);
    assert.equal(physical.payload.asset_type, 'gold');
    assert.equal(physical.payload.gold_sub_type, 'physical');
    assert.equal(physical.payload.symbol, 'AU9999');
    assert.equal(physical.payload.currency, 'CNY');
    assert.equal(physical.payload.name, '实物金条（AU9999）');
    assert.equal(physical.payload.quantity, '10');
    assert.equal(physical.payload.cost_amount, '7800');
    assert.equal(physical.payload.cost_price, undefined);

    const accumulated = deriveSavePayload({
      assetType: 'gold',
      goldSubType: 'accumulated',
      bankCode: 'ICBC',
      name: '工商银行积存金',
      marketValue: '4000',
      profit: '100',
      quantity: '5.123',
    });
    assert.equal(accumulated.ok, true);
    assert.equal(accumulated.payload.symbol, 'ICBC');
    assert.equal(accumulated.payload.bank_code, 'ICBC');
    assert.equal(accumulated.payload.gold_sub_type, 'accumulated');
    assert.equal(deriveSavePayload({
      assetType: 'gold',
      goldSubType: 'accumulated',
      marketValue: '1',
      profit: '0',
    }).errorKey, 'positions.errorBank');
  });

  it('derives gold payload from grams and optional profit', () => {
    assert.equal(estimatedGoldMarketValue('10', '800'), 8000);
    assert.equal(estimatedGoldMarketValue('', '800'), null);
    assert.equal(estimatedGoldMarketValue('10', null), null);

    const zeroProfit = deriveSavePayload({
      assetType: 'gold',
      goldSubType: 'physical',
      marketValue: '8000',
      profit: '0',
      quantity: '10',
    });
    assert.equal(zeroProfit.ok, true);
    assert.equal(zeroProfit.payload.quantity, '10');
    assert.equal(zeroProfit.payload.cost_amount, '8000');
    assert.equal(zeroProfit.payload.cost_price, undefined);

    const emptyProfit = deriveSavePayload({
      assetType: 'gold',
      goldSubType: 'physical',
      marketValue: '8000',
      profit: '',
      quantity: '10',
    });
    assert.equal(emptyProfit.ok, true);
    assert.equal(emptyProfit.payload.cost_amount, '8000');
    assert.equal(emptyProfit.payload.cost_price, undefined);

    const withProfit = deriveSavePayload({
      assetType: 'gold',
      goldSubType: 'accumulated',
      bankCode: 'ICBC',
      marketValue: '8000',
      profit: '200',
      quantity: '10',
    });
    assert.equal(withProfit.ok, true);
    assert.equal(withProfit.payload.cost_amount, '7800');
    assert.equal(withProfit.payload.cost_price, undefined);

    assert.equal(deriveSavePayload({
      assetType: 'gold',
      goldSubType: 'physical',
      marketValue: '8000',
      profit: '0',
    }).errorKey, 'positions.errorGrams');
  });

  it('prefers gold cost_price over cost_amount when cost gold price is filled', () => {
    const onlyProfit = deriveSavePayload({
      assetType: 'gold',
      goldSubType: 'physical',
      marketValue: '8000',
      profit: '200',
      quantity: '10',
    });
    assert.equal(onlyProfit.ok, true);
    assert.equal(onlyProfit.payload.quantity, '10');
    assert.equal(onlyProfit.payload.cost_amount, '7800');
    assert.equal(onlyProfit.payload.cost_price, undefined);

    const onlyCostPrice = deriveSavePayload({
      assetType: 'gold',
      goldSubType: 'physical',
      quantity: '10',
      costPrice: '750',
    });
    assert.equal(onlyCostPrice.ok, true);
    assert.equal(onlyCostPrice.payload.quantity, '10');
    assert.equal(onlyCostPrice.payload.cost_price, '750');
    assert.equal(onlyCostPrice.payload.cost_amount, undefined);

    const bothFilled = deriveSavePayload({
      assetType: 'gold',
      goldSubType: 'accumulated',
      bankCode: 'ICBC',
      marketValue: '8000',
      profit: '200',
      quantity: '10',
      costPrice: '750',
    });
    assert.equal(bothFilled.ok, true);
    assert.equal(bothFilled.payload.quantity, '10');
    assert.equal(bothFilled.payload.cost_price, '750');
    assert.equal(bothFilled.payload.cost_amount, undefined);
  });

  it('formats UTC Z quote clocks in Beijing time instead of slicing raw UTC HH:MM:SS', () => {
    assert.equal(formatBeijingClock('2026-12-10T05:23:39.500823Z'), '13:23:39');
    assert.equal(formatBeijingClock('2026-12-09T20:59:59.000000Z'), '04:59:59');
    assert.equal(formatBeijingClock('2026-12-09 15:00:00'), '15:00:00');
    assert.equal(formatBeijingClock('2026-12-09'), '');
  });

  it('compares heterogeneous quote timestamps by epoch ms rather than lexicographical strings', () => {
    // 06:00:00Z (= 14:00:00+08:00) 比 13:30:00+08:00 晚，字典序比较会错判为更早
    const winner = latestQuoteTime({
      'stock:000426': { quote_time: '2026-12-10T13:30:00+08:00' },
      'stock:600519': { quote_time: '2026-12-10T06:00:00.000000Z' },
    });
    assert.equal(winner, '2026-12-10T06:00:00.000000Z');
    assert.ok(parseQuoteTimeMs('2026-12-10T06:00:00.000000Z') > parseQuoteTimeMs('2026-12-10T13:30:00+08:00'));
  });

  it('uses America/New_York date for US holdings open-day detection across Beijing midnight', () => {
    // UTC 2026-12-09 20:00 = 北京 2026-12-10 04:00 = 纽约 2026-12-09 15:00 (EST)
    const usHolding = { asset_type: 'stock', market: 'US', symbol: 'AAPL', created_at: '2026-12-09T20:00:00Z' };
    assert.equal(marketTimezoneForHolding(usHolding), 'America/New_York');
    assert.equal(holdingOpenDate(usHolding), '2026-12-09');
    assert.equal(marketYmd(usHolding, new Date('2026-12-09T20:30:00Z')), '2026-12-09');
    assert.equal(marketYmd({ market: 'CN' }, new Date('2026-12-09T20:30:00Z')), '2026-12-10');
  });
});
