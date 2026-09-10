/**
 * 持仓计算（文档 §9）。
 * - 股票：市值/收益/今日收益均按行情。
 * - 基金：按最新净值计入总资产与总持仓收益；今日收益/今日收益率不计入（M2 无盘中估算）。
 * - 黄金：仍无行情，不参与汇总。
 * 录入口径：市值+收益 → cost_amount；无数量 → 不反推成本价（列表展示 --）。
 */

export const QUOTE_ASSET_TYPES = new Set(['stock', 'hk', 'us']);
export const VALUED_ASSET_TYPES = new Set(['stock', 'hk', 'us', 'fund']);
export const HOLDING_ASSET_TYPES = new Set(['stock', 'hk', 'us', 'fund']);

export function toNumber(value) {
  if (value == null || value === '') return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}

export function defaultsForAssetType(assetType) {
  const type = String(assetType || 'stock').toLowerCase();
  if (type === 'hk') return { market: 'HK', currency: 'HKD' };
  if (type === 'us') return { market: 'US', currency: 'USD' };
  if (type === 'fund') return { market: 'CN', currency: 'CNY' };
  return { market: 'CN', currency: 'CNY' };
}

export function normalizeCurrency(value) {
  const ccy = String(value || 'CNY').toUpperCase();
  if (ccy === 'USD' || ccy === 'HKD') return ccy;
  return 'CNY';
}

export function matchSearchItem(item, assetType) {
  const type = String(item?.type || '').toLowerCase();
  const market = String(item?.market || '').toUpperCase();
  if (assetType === 'hk') return type === 'hk' || market === 'HK';
  if (assetType === 'us') return type === 'us' || market === 'US';
  if (assetType === 'fund') return type === 'fund';
  if (type === 'hk' || type === 'us' || type === 'fund') return false;
  return type === 'stock' || type === '' || market === 'CN' || market === '';
}

export function computeHoldingMetrics(holding, quote) {
  const assetType = String(holding?.asset_type || '').toLowerCase();
  const quantity = toNumber(holding?.quantity);
  const costAmount = toNumber(holding?.cost_amount);
  const costPrice = toNumber(holding?.cost_price);
  const currency = normalizeCurrency(holding?.currency);
  const valued = VALUED_ASSET_TYPES.has(assetType);
  const isFund = assetType === 'fund';
  if (!valued) {
    return {
      quoted: false,
      quantity,
      costAmount,
      costPrice,
      price: null,
      prevClose: null,
      changePct: null,
      navDate: null,
      marketValue: null,
      pnl: null,
      pnlRate: null,
      todayPnl: null,
      currency,
    };
  }

  const price = toNumber(quote?.price);
  const prevClose = toNumber(quote?.prev_close);
  let changePct = toNumber(quote?.change_pct);
  if (!isFund && changePct == null && price != null && prevClose) {
    changePct = ((price - prevClose) / prevClose) * 100;
  }
  const marketValue = quantity != null && price != null ? quantity * price : null;
  const pnl = marketValue != null && costAmount != null ? marketValue - costAmount : null;
  const pnlRate = pnl != null && costAmount ? pnl / costAmount : null;
  // 基金今日涨跌/今日收益固定不估（M2）；仅股票用昨收算 todayPnl。
  const todayPnl = !isFund && quantity != null && price != null && prevClose != null
    ? quantity * (price - prevClose)
    : null;
  return {
    quoted: true,
    quantity,
    costAmount,
    costPrice,
    price,
    prevClose,
    changePct: isFund ? null : changePct,
    navDate: quote?.nav_date || null,
    marketValue,
    pnl,
    pnlRate,
    todayPnl,
    currency,
  };
}

function fxRate(fx, currency) {
  if (currency === 'USD') return toNumber(fx?.USDCNY);
  if (currency === 'HKD') return toNumber(fx?.HKDCNY);
  return 1;
}

export function computeSummary(metricsList, fx) {
  const byCurrency = { CNY: 0, USD: 0, HKD: 0 };
  const hasCurrency = { CNY: false, USD: false, HKD: false };
  let costCny = 0;
  let pnlCny = 0;
  let todayCny = 0;
  let hasQuoted = false;
  let fxMissing = false;

  // 基金计入总资产/总持仓收益；todayPnl 对基金恒为 null，故今日收益只含股票。
  for (const metrics of metricsList || []) {
    if (!metrics?.quoted || metrics.marketValue == null) continue;
    hasQuoted = true;
    const currency = normalizeCurrency(metrics.currency);
    byCurrency[currency] += metrics.marketValue;
    hasCurrency[currency] = true;
    const rate = fxRate(fx, currency);
    if (rate == null) {
      fxMissing = true;
      continue;
    }
    if (metrics.costAmount != null) costCny += metrics.costAmount * rate;
    if (metrics.pnl != null) pnlCny += metrics.pnl * rate;
    if (metrics.todayPnl != null) todayCny += metrics.todayPnl * rate;
  }

  const totalCny = fxMissing
    ? null
    : byCurrency.CNY
      + (hasCurrency.USD ? byCurrency.USD * (toNumber(fx?.USDCNY) || 0) : 0)
      + (hasCurrency.HKD ? byCurrency.HKD * (toNumber(fx?.HKDCNY) || 0) : 0);

  return {
    byCurrency,
    hasCurrency,
    totalCny,
    totalPnlCny: fxMissing ? null : pnlCny,
    totalReturnRate: !fxMissing && costCny ? pnlCny / costCny : null,
    todayPnlCny: fxMissing ? null : todayCny,
    fxMissing,
    fxNeeded: hasCurrency.USD || hasCurrency.HKD,
    hasQuoted,
  };
}

export function latestQuoteTime(quotes) {
  let latest = '';
  Object.values(quotes || {}).forEach((quote) => {
    const value = quote?.quote_time;
    if (value && String(value) > latest) latest = String(value);
  });
  return latest || null;
}

export function deriveSavePayload(form) {
  const assetType = String(form?.assetType || '').toLowerCase();
  const symbol = String(form?.symbol || '').trim();
  if (!HOLDING_ASSET_TYPES.has(assetType)) {
    return { ok: false, errorKey: 'positions.errorAssetType' };
  }
  if (!symbol) {
    return { ok: false, errorKey: 'positions.errorSymbol' };
  }
  const marketValue = toNumber(form?.marketValue);
  const profit = toNumber(form?.profit);
  if (marketValue == null) {
    return { ok: false, errorKey: 'positions.errorMarketValue' };
  }
  if (profit == null) {
    return { ok: false, errorKey: 'positions.errorProfit' };
  }

  const costAmount = marketValue - profit;
  const quantity = toNumber(form?.quantity);
  const costPrice = toNumber(form?.costPrice);
  const defaults = defaultsForAssetType(assetType);
  const payload = {
    asset_type: assetType,
    symbol,
    name: String(form?.name || '').trim(),
    market: form?.market || defaults.market,
    currency: form?.currency || defaults.currency,
    buy_date: String(form?.buyDate || '').trim() || null,
    account: String(form?.account || '').trim() || null,
    note: String(form?.note || '').trim() || null,
  };

  if (quantity != null && quantity > 0) {
    payload.quantity = String(quantity);
    if (costPrice != null) {
      payload.cost_price = String(costPrice);
    } else {
      payload.cost_amount = String(costAmount);
    }
  } else {
    // 市值+收益→成本金额；无数量→不隐式 1 股，也不反推成本价。
    payload.cost_amount = String(costAmount);
  }
  return { ok: true, payload };
}

export function toUpdateBody(payload) {
  return {
    quantity: payload.quantity ?? null,
    cost_price: payload.cost_price ?? null,
    cost_amount: payload.cost_amount ?? null,
    buy_date: payload.buy_date,
    account: payload.account,
    note: payload.note,
  };
}

export function impliedCostPrice(marketValue, profit, quantity) {
  const mv = toNumber(marketValue);
  const pnl = toNumber(profit);
  const qty = toNumber(quantity);
  if (mv == null || pnl == null || qty == null || qty === 0) return null;
  return (mv - pnl) / qty;
}
