/**
 * 持仓计算（文档 §9）。
 * - 股票：市值/收益按行情；今日收益建仓当日用成本价、过夜后用昨收。
 * - 基金：按最新净值计入总资产与总持仓收益；列表日收益 = 份额 × (最新净值 − 基准)
 *   （建仓日基准=成本净值，过夜基准=昨净值），不计入总览今日收益。
 *   列表估算收益 = 份额 × (estimate_nav − prev_close)；缺任一端则为 null。
 * - 黄金：AU9999 / AU(T+D) 参考价计入总资产与今日收益（建仓日口径同股票）；prev_close 缺失则今日收益为 null。
 * 录入口径：股票/基金 市值+收益 → cost_amount；无数量 → 不反推成本价（列表展示 --）。
 * 黄金：克重×实时金价自动填入市值（可改）；成本金价优先则传 quantity+cost_price，
 * 否则传 quantity+cost_amount=市值−收益（收益空按 0）。
 */

export const QUOTE_ASSET_TYPES = new Set(['stock', 'hk', 'us']);
export const VALUED_ASSET_TYPES = new Set(['stock', 'hk', 'us', 'fund', 'gold']);
export const HOLDING_ASSET_TYPES = new Set(['stock', 'hk', 'us', 'fund', 'gold']);
export const GOLD_SUB_TYPES = new Set(['accumulated', 'physical']);
export const PHYSICAL_GOLD_SYMBOL = 'AU9999';
export const PHYSICAL_GOLD_NAME = '实物金条（AU9999）';

export function toNumber(value) {
  if (value == null || value === '') return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}

/** 前端本地时区（部署为 Asia/Shanghai）的当天 YYYY-MM-DD。 */
export function localTodayYmd(now = new Date()) {
  const y = now.getFullYear();
  const m = String(now.getMonth() + 1).padStart(2, '0');
  const d = String(now.getDate()).padStart(2, '0');
  return `${y}-${m}-${d}`;
}

/** Asia/Shanghai 日历日 YYYY-MM-DD。 */
export function shanghaiYmd(now = new Date()) {
  return new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Shanghai',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).format(now);
}

/** 标的所在交易所时区（CN→Asia/Shanghai, HK→Asia/Hong_Kong, US/GLOBAL→America/New_York）。 */
export function marketTimezoneForHolding(holding) {
  const mkt = String(holding?.market || '').trim().toUpperCase();
  const type = String(holding?.asset_type || '').trim().toLowerCase();
  if (mkt === 'US' || mkt === 'USA' || mkt === 'GLOBAL' || type === 'us') return 'America/New_York';
  if (mkt === 'HK' || mkt === 'HKEX' || type === 'hk') return 'Asia/Hong_Kong';
  return 'Asia/Shanghai';
}

export function marketYmd(holding, now = new Date()) {
  return new Intl.DateTimeFormat('en-CA', {
    timeZone: marketTimezoneForHolding(holding),
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).format(now);
}

function parseCreatedAt(createdAt, timeZone = 'Asia/Shanghai') {
  const text = String(createdAt || '').trim();
  if (!text) return null;
  if (/^\d{4}-\d{2}-\d{2}$/.test(text)) return text;
  let normalized = text;
  if (/^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(\.\d+)?$/.test(text)) {
    normalized = `${text.replace(' ', 'T')}Z`;
  } else if (text.includes(' ') && !text.includes('T')) {
    normalized = text.replace(' ', 'T');
  }
  const parsed = new Date(normalized);
  if (Number.isNaN(parsed.getTime())) return text.slice(0, 10);
  return new Intl.DateTimeFormat('en-CA', {
    timeZone,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).format(parsed);
}

/** 建仓日：buy_date 优先，否则把 created_at 转到标的所在交易所日历。 */
export function holdingOpenDate(holding) {
  const buyDate = String(holding?.buy_date ?? '').trim();
  if (buyDate) return buyDate.slice(0, 10);
  return parseCreatedAt(holding?.created_at, marketTimezoneForHolding(holding));
}

function isOpenedToday(holding, now) {
  const openDate = holdingOpenDate(holding);
  return Boolean(openDate) && openDate === marketYmd(holding, now);
}

/** 建仓当日用成本价（或 cost_amount/quantity）；过夜用昨收。成本不可得则 null。 */
export function todayPnlBaseline(holding, prevClose, now = new Date()) {
  if (isOpenedToday(holding, now)) {
    const costPrice = toNumber(holding?.cost_price);
    if (costPrice != null) return costPrice;
    const quantity = toNumber(holding?.quantity);
    const costAmount = toNumber(holding?.cost_amount);
    if (quantity != null && quantity !== 0 && costAmount != null) {
      return costAmount / quantity;
    }
    return null;
  }
  return toNumber(prevClose);
}

export function defaultsForAssetType(assetType) {
  const type = String(assetType || 'stock').toLowerCase();
  if (type === 'hk') return { market: 'HK', currency: 'HKD' };
  if (type === 'us') return { market: 'US', currency: 'USD' };
  if (type === 'fund') return { market: 'CN', currency: 'CNY' };
  if (type === 'gold') return { market: 'SGE', currency: 'CNY' };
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
      assetType,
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
      todayPnlRate: null,
      estimateNav: null,
      estimateChangePct: null,
      estimatePnl: null,
      currency,
    };
  }

  const price = toNumber(quote?.price);
  const prevClose = toNumber(quote?.prev_close);
  const accumNav = isFund ? toNumber(quote?.accum_nav) : null;
  const previousAccum = isFund ? toNumber(quote?.previous_accum) : null;
  const estimateNav = isFund ? toNumber(quote?.estimate_nav) : null;
  const estimateChangePct = isFund ? toNumber(quote?.estimate_change_pct) : null;
  let changePct = toNumber(quote?.change_pct);
  if (!isFund && changePct == null && price != null && prevClose) {
    changePct = ((price - prevClose) / prevClose) * 100;
  }
  const marketValue = quantity != null && price != null ? quantity * price : null;
  const pnl = marketValue != null && costAmount != null ? marketValue - costAmount : null;
  const pnlRate = pnl != null && costAmount ? pnl / costAmount : null;
  // 股票/黄金/基金列表日收益：建仓当日基准=成本价（基金=成本净值）。
  // 基金过夜日收益优先累计净值差，避免除息日单位净值下跌造成假亏损。
  let todayPnl = null;
  let todayPnlRate = null;
  if (quantity != null) {
    const openedToday = isOpenedToday(holding);
    if (isFund && !openedToday && accumNav != null && previousAccum != null) {
      todayPnl = quantity * (accumNav - previousAccum);
      todayPnlRate = previousAccum !== 0 ? (accumNav - previousAccum) / previousAccum : null;
    } else if (price != null) {
      const baseline = todayPnlBaseline(holding, prevClose);
      if (baseline != null) {
        todayPnl = quantity * (price - baseline);
        todayPnlRate = baseline !== 0 ? (price - baseline) / baseline : null;
      }
    }
  }
  const estimatePnl = (
    isFund && quantity != null && estimateNav != null && prevClose != null
      ? quantity * (estimateNav - prevClose)
      : null
  );
  return {
    assetType,
    quoted: price != null,
    quantity,
    costAmount,
    costPrice,
    price,
    prevClose,
    changePct,
    navDate: quote?.nav_date || null,
    marketValue,
    pnl,
    pnlRate,
    todayPnl,
    todayPnlRate,
    estimateNav,
    estimateChangePct,
    estimatePnl,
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

  // 基金计入总资产/总持仓收益；基金 todayPnl 只进列表，总览今日收益仅含股票与黄金。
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
    if (metrics.todayPnl != null && metrics.assetType !== 'fund') todayCny += metrics.todayPnl * rate;
  }

  const totalCny = fxMissing
    ? null
    : byCurrency.CNY
      + (hasCurrency.USD ? byCurrency.USD * (toNumber(fx?.USDCNY) || 0) : 0)
      + (hasCurrency.HKD ? byCurrency.HKD * (toNumber(fx?.HKDCNY) || 0) : 0);

  if (!hasQuoted) {
    return {
      byCurrency,
      hasCurrency,
      totalCny: null,
      totalPnlCny: null,
      totalReturnRate: null,
      todayPnlCny: null,
      fxMissing,
      fxNeeded: hasCurrency.USD || hasCurrency.HKD,
      hasQuoted: false,
    };
  }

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

/** Tab 内持仓聚合：市值合计、收益合计、收益合计/成本合计（统一折人民币）。
 *  todayEstimatePnlCny = 各行估算收益之和（份额×(估算净值−昨净值)）；缺项按 0。
 */
export function computeTabSummary(metricsList, fx) {
  let marketValueCny = 0;
  let pnlCny = 0;
  let costCny = 0;
  let todayEstimatePnlCny = 0;
  let fxMissing = false;
  let hasQuoted = false;

  for (const metrics of metricsList || []) {
    const rate = fxRate(fx, normalizeCurrency(metrics?.currency));
    if (metrics?.estimatePnl != null && rate != null) {
      todayEstimatePnlCny += metrics.estimatePnl * rate;
    }
    if (!metrics?.quoted || metrics.marketValue == null) continue;
    hasQuoted = true;
    if (rate == null) {
      fxMissing = true;
      continue;
    }
    marketValueCny += metrics.marketValue * rate;
    if (metrics.pnl != null) pnlCny += metrics.pnl * rate;
    if (metrics.costAmount != null) costCny += metrics.costAmount * rate;
  }

  if (!hasQuoted || fxMissing) {
    return {
      marketValueCny: null,
      pnlCny: null,
      pnlRate: null,
      todayEstimatePnlCny,
      fxMissing,
    };
  }

  return {
    marketValueCny,
    pnlCny,
    pnlRate: costCny ? pnlCny / costCny : null,
    todayEstimatePnlCny,
    fxMissing: false,
  };
}

export function parseQuoteTimeMs(value) {
  const text = String(value || '').trim();
  if (!text) return NaN;
  if (/^\d{14}$/.test(text)) {
    return Date.parse(`${text.slice(0, 4)}-${text.slice(4, 6)}-${text.slice(6, 8)}T${text.slice(8, 10)}:${text.slice(10, 12)}:${text.slice(12, 14)}+08:00`);
  }
  if (/^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}/.test(text)) {
    let normalized = text.includes('T') ? text : text.replace(' ', 'T');
    if (/[zZ]$/.test(normalized)) {
      normalized = `${normalized.slice(0, -1)}Z`;
    } else if (/[+-]\d{4}$/.test(normalized)) {
      normalized = `${normalized.slice(0, -2)}:${normalized.slice(-2)}`;
    } else if (!/[+-]\d{2}:\d{2}$/.test(normalized)) {
      normalized = `${normalized}+08:00`;
    }
    return Date.parse(normalized);
  }
  if (/^\d{4}-\d{2}-\d{2}$/.test(text)) {
    return Date.parse(`${text}T00:00:00+08:00`);
  }
  return Date.parse(text);
}

export function formatBeijingClock(value) {
  if (!value) return '';
  const text = String(value).trim();
  if (/^\d{4}-\d{2}-\d{2}$/.test(text) || /^\d{8}$/.test(text)) return '';
  if (/^\d{2}:\d{2}:\d{2}$/.test(text)) return text;
  const ms = parseQuoteTimeMs(text);
  if (Number.isFinite(ms)) {
    return new Intl.DateTimeFormat('zh-CN', {
      timeZone: 'Asia/Shanghai',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hourCycle: 'h23',
    }).format(new Date(ms));
  }
  const match = text.match(/(\d{2}:\d{2}:\d{2})/);
  return match ? match[1] : text;
}

export function latestQuoteTime(quotes) {
  let latest = null;
  let latestMs = -Infinity;
  Object.values(quotes || {}).forEach((quote) => {
    const value = quote?.quote_time;
    if (!value) return;
    const text = String(value).trim();
    if (!text) return;
    const ms = parseQuoteTimeMs(text);
    if (Number.isFinite(ms)) {
      if (ms > latestMs || (ms === latestMs && latest === null)) {
        latest = text;
        latestMs = ms;
      }
      return;
    }
    if (latestMs === -Infinity && (latest === null || text > latest)) {
      latest = text;
    }
  });
  return latest;
}

/** 黄金录入：市值 = 克重 × 实时金价；缺任一端则无法估算。 */
export function estimatedGoldMarketValue(quantity, livePrice) {
  const qty = toNumber(quantity);
  const price = toNumber(livePrice);
  if (qty == null || qty <= 0 || price == null) return null;
  return qty * price;
}

export function deriveSavePayload(form) {
  const assetType = String(form?.assetType || '').toLowerCase();
  const isGold = assetType === 'gold';
  const goldSubType = String(form?.goldSubType || '').toLowerCase();
  const bankCode = String(form?.bankCode || '').trim();
  let symbol = String(form?.symbol || '').trim();
  let name = String(form?.name || '').trim();
  if (!HOLDING_ASSET_TYPES.has(assetType)) {
    return { ok: false, errorKey: 'positions.errorAssetType' };
  }
  if (isGold) {
    if (!GOLD_SUB_TYPES.has(goldSubType)) {
      return { ok: false, errorKey: 'positions.errorGoldSubType' };
    }
    if (goldSubType === 'physical') {
      symbol = PHYSICAL_GOLD_SYMBOL;
      name = name || PHYSICAL_GOLD_NAME;
    } else {
      if (!bankCode) {
        return { ok: false, errorKey: 'positions.errorBank' };
      }
      symbol = bankCode;
    }
  }
  if (!symbol) {
    return { ok: false, errorKey: 'positions.errorSymbol' };
  }
  const marketValue = toNumber(form?.marketValue);
  const profit = toNumber(form?.profit);
  const quantity = toNumber(form?.quantity);
  const costPrice = toNumber(form?.costPrice);
  const defaults = defaultsForAssetType(assetType);
  const payload = {
    asset_type: assetType,
    symbol,
    name,
    market: form?.market || defaults.market,
    currency: isGold ? 'CNY' : (form?.currency || defaults.currency),
    buy_date: String(form?.buyDate || '').trim() || null,
    account: String(form?.fee || form?.account || '').trim() || null,
    note: String(form?.note || '').trim() || null,
  };
  if (isGold) {
    payload.gold_sub_type = goldSubType;
    if (goldSubType === 'accumulated') {
      payload.bank_code = bankCode;
    }
    if (quantity == null || quantity <= 0) {
      return { ok: false, errorKey: 'positions.errorGrams' };
    }
    payload.quantity = String(quantity);
    // 成本金价已填 → quantity + cost_price（后端补全 cost_amount=克重×成本金价）。
    if (costPrice != null) {
      payload.cost_price = String(costPrice);
      return { ok: true, payload };
    }
    if (marketValue == null) {
      return { ok: false, errorKey: 'positions.errorMarketValue' };
    }
    // 成本金价空 → quantity + cost_amount=市值−收益（收益空按 0）。
    const profitOrZero = profit == null ? 0 : profit;
    payload.cost_amount = String(marketValue - profitOrZero);
    return { ok: true, payload };
  }
  if (marketValue == null) {
    return { ok: false, errorKey: 'positions.errorMarketValue' };
  }
  if (profit == null) {
    return { ok: false, errorKey: 'positions.errorProfit' };
  }

  const costAmount = marketValue - profit;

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
