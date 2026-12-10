import { finiteNumber } from '../features/investment/utils.js';

export const DETAIL_TYPES = ['stock', 'hk', 'us', 'fund', 'etf', 'metal'];
export function instrumentTarget(item = {}) {
  const symbol = String(item.symbol || item.code || '').trim();
  if (!symbol || !DETAIL_TYPES.includes(item.type)) return null;
  return { symbol, type: item.type, market: item.market || '', exchange: item.exchange || '', name: item.name || '' };
}
export function metricValue(metric, language = 'zh') {
  const n = finiteNumber(metric?.value);
  if (n === null || metric?.available === false) return '—';
  const locale = language === 'en' ? 'en-US' : 'zh-CN';
  if (metric.unit === 'currency' && Math.abs(n) >= 1e6) {
    if (language === 'en') return `${(n / (Math.abs(n) >= 1e9 ? 1e9 : 1e6)).toLocaleString(locale, { maximumFractionDigits: 2 })}${Math.abs(n) >= 1e9 ? 'B' : 'M'}`;
    return `${(n / (Math.abs(n) >= 1e8 ? 1e8 : 1e4)).toLocaleString(locale, { maximumFractionDigits: 2 })}${Math.abs(n) >= 1e8 ? '亿' : '万'}`;
  }
  return `${n.toLocaleString(locale, { maximumFractionDigits: metric.decimals ?? 2 })}${metric.unit === '%' ? '%' : metric.unit === 'x' ? language === 'en' ? ' times' : '倍' : ''}`;
}

// A missing PE says nothing about profitability. Industry evidence only selects a view,
// never a lifecycle label, valuation conclusion or automatic investment recommendation.
export function defaultResearch(instrument = {}) {
  if (/银行|\bbanks?\b/i.test(instrument.industry || '')) return 'bank';
  if (instrument.profitability === 'loss') return 'unprofitable';
  return 'quality';
}

export const RESEARCH = {
  growth: { label: ['盈利成长', 'Profitable growth'], keys: ['forward_pe', 'revenue_growth', 'profit_growth', 'gross_margin'], questions: [['收入增长来自量、价，还是并购？', 'Does growth come from volume, pricing or acquisitions?'], ['盈利预测对应哪一年，兑现依赖哪些假设？', 'Which forecast year and assumptions support earnings?'], ['增长能否转化为经营现金流？', 'Does growth translate into operating cash flow?']], boundary: ['前瞻 PE 需区分预测年度；高增长不等于合理估值。', 'Distinguish forecast years. High growth alone does not justify a valuation.'] },
  unprofitable: { label: ['未盈利成长', 'Unprofitable growth'], keys: ['ev_sales', 'revenue_growth', 'gross_margin', 'market_cap'], questions: [['毛利与单位经济能否改善？', 'Can gross margins and unit economics improve?'], ['现金消耗、融资需求和摊薄风险如何？', 'What are cash burn, funding needs and dilution risks?'], ['实现盈亏平衡需要怎样的收入规模？', 'What revenue scale is needed to break even?']], boundary: ['亏损企业 PE 不适用；EV/Sales 和现金跑道须有同期间的数据才能计算。', 'PE is unsuitable for loss-making firms. EV/Sales and runway require consistent underlying data.'] },
  quality: { label: ['质量复利', 'Quality compounder'], keys: ['roe', 'roic', 'net_margin', 'revenue_growth'], questions: [['竞争优势能否持续支撑资本回报？', 'Can competitive advantages sustain capital returns?'], ['利润能否持续转化为自由现金流？', 'Do profits consistently convert into free cash flow?'], ['再投资机会与当前估值是否匹配？', 'Do reinvestment opportunities support the valuation?']], boundary: ['ROE 可能受杠杆影响；ROIC 与现金流需采用一致期间和定义。', 'Leverage can lift ROE. Compare ROIC and cash flow using consistent periods and definitions.'] },
  bank: { label: ['银行价值', 'Bank value'], keys: ['pb', 'roe', 'nim', 'npl_ratio', 'provision_coverage', 'cet1'], questions: [['PB 与可持续 ROE 是否匹配？', 'Is PB consistent with sustainable ROE?'], ['息差、信用成本和资产质量如何变化？', 'How are margins, credit costs and asset quality changing?'], ['资本充足率是否支持分红和扩张？', 'Does capital adequacy support dividends and growth?']], boundary: ['低 PB 不直接代表便宜。净息差、不良率、拨备和 CET1 缺失时需要补充披露资料。', 'Low PB alone does not imply value. Missing NIM, NPL, provision or CET1 data requires further disclosures.'] },
  dividend: { label: ['分红现金流', 'Dividend & cash flow'], keys: ['dividend_yield', 'fcf_yield', 'debt_ratio', 'profit_growth'], questions: [['股息是常规分红还是特别分红？', 'Is the dividend recurring or special?'], ['现金流与资本开支能否覆盖分红？', 'Can cash flow cover capex and dividends?'], ['负债到期和再融资是否影响分红？', 'Could refinancing or debt maturities affect payouts?']], boundary: ['历史股息不保证未来分红；金融企业不宜套用非金融 FCF 口径。', 'Historical dividends do not guarantee future payouts. Non-financial FCF definitions do not fit banks.'] },
  cyclical: { label: ['周期与资源', 'Cyclical & resources'], keys: ['pe', 'pb', 'gross_margin', 'debt_ratio'], questions: [['当前利润处于周期的哪个位置？', 'Where do current earnings sit in the cycle?'], ['供需、库存和成本曲线怎样变化？', 'How are supply, inventories and cost curves changing?'], ['低谷现金流与负债承受力如何？', 'Can cash flow and the balance sheet withstand a downturn?']], boundary: ['峰值利润下的低 PE 可能误导；正常化估值必须说明周期与利润假设。', 'Low PE on peak earnings can mislead. Normalized valuation needs explicit cycle assumptions.'] },
  reit: { label: ['权益 REIT', 'Equity REIT'], keys: ['dividend_yield', 'debt_ratio', 'pb', 'market_cap'], questions: [['出租率、租金与续租情况如何？', 'How are occupancy, rents and lease renewals evolving?'], ['FFO/AFFO 与分红覆盖是否稳定？', 'Are FFO/AFFO and dividend coverage sustainable?'], ['NAV 假设与融资成本是否合理？', 'Are NAV assumptions and financing costs reasonable?']], boundary: ['净利润不能代替 FFO/AFFO。缺少专题披露时不生成相关倍数。', 'Net income is not FFO/AFFO. No multiples are generated without the relevant disclosures.'] },
  special: { label: ['特殊情形 / 多元业务', 'Special situations / diversified'], keys: ['market_cap', 'pb', 'net_margin', 'debt_ratio'], questions: [['各业务价值和净债务如何拆分？', 'How should segment values and net debt be separated?'], ['重组或修复依赖哪些可验证里程碑？', 'Which milestones underpin restructuring or recovery?'], ['基准、乐观、悲观情景的假设是什么？', 'What assumptions define base, upside and downside cases?']], boundary: ['SOTP 和情景估值是带假设的研究结果，不能作为现成报价展示。', 'SOTP and scenario valuations depend on assumptions; they are not quoted facts.'] },
};

export function selectResearchMetrics(metrics = [], view = 'quality') {
  const keys = RESEARCH[view]?.keys || RESEARCH.quality.keys;
  return keys.map((key) => {
    const candidates = metrics.filter((m) => m.key === key);
    if (key === 'forward_pe') candidates.sort((a, b) => String(a.period || '9999').localeCompare(String(b.period || '9999')));
    return candidates.find((m) => m.available && finiteNumber(m.value) !== null) || candidates[0] || { key, value: null, available: false };
  });
}

export function detailQuestion(target, view, language) {
  const name = `${target.name || target.symbol} (${target.symbol})`;
  const framework = RESEARCH[view]?.label[language === 'en' ? 1 : 0];
  return language === 'en'
    ? `Please analyze ${name}${framework ? ` using the ${framework} framework` : ''}. Verify sources and reporting dates, distinguish facts from assumptions, and explain key risks.`
    : `请分析 ${name}${framework ? `，采用「${framework}」研究框架` : ''}。请核实数据来源和报告日期，区分事实与假设，并说明关键风险。`;
}

const BEIJING_TIMEZONE = 'Asia/Shanghai';
const GLOBAL_METAL_CODES = new Set(['XAUUSD', 'XAGUSD', 'GC', 'HF_XAU', 'HF_XAG', 'HF_GC']);

export function marketTimezone(market, type, symbol) {
  const sym = String(symbol || '').trim().toUpperCase();
  if (GLOBAL_METAL_CODES.has(sym)) return 'America/New_York';
  const mkt = String(market || '').trim().toUpperCase();
  if (mkt === 'US' || mkt === 'USA' || mkt === 'GLOBAL' || mkt === 'FX') return 'America/New_York';
  if (mkt === 'HK' || mkt === 'HKG' || mkt === 'HKEX') return 'Asia/Hong_Kong';
  const kind = String(type || '').trim().toLowerCase();
  if (kind === 'us') return 'America/New_York';
  if (kind === 'hk') return 'Asia/Hong_Kong';
  return BEIJING_TIMEZONE;
}

export function inferEffectiveMarket(instrument, target) {
  const explicit = String(instrument?.market || target?.market || '').trim().toUpperCase();
  if (explicit) return explicit;
  const sym = String(instrument?.symbol || target?.symbol || '').trim().toUpperCase();
  if (GLOBAL_METAL_CODES.has(sym)) return 'GLOBAL';
  const kind = String(target?.type || instrument?.type || '').trim().toLowerCase();
  if (kind === 'us') return 'US';
  if (kind === 'hk') return 'HK';
  return 'CN';
}

function parseTimestampMs(value) {
  const text = String(value || '').trim();
  if (!text || /^\d{8}$/.test(text) || /^\d{4}-\d{2}-\d{2}$/.test(text)) return NaN;
  if (/^\d{14}$/.test(text)) {
    return Date.parse(`${text.slice(0, 4)}-${text.slice(4, 6)}-${text.slice(6, 8)}T${text.slice(8, 10)}:${text.slice(10, 12)}:${text.slice(12, 14)}+08:00`);
  }
  if (!/^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}/.test(text)) return NaN;
  let normalized = text.includes('T') ? text : text.replace(' ', 'T');
  if (/[zZ]$/.test(normalized)) {
    normalized = `${normalized.slice(0, -1)}Z`;
  } else if (/[+-]\d{4}$/.test(normalized)) {
    normalized = `${normalized.slice(0, -2)}:${normalized.slice(-2)}`;
  } else if (!/[+-]\d{2}:\d{2}$/.test(normalized)) {
    // Naive timestamps default to Beijing time rather than browser local timezone.
    normalized = `${normalized}+08:00`;
  }
  return Date.parse(normalized);
}

function beijingParts(ms) {
  const parts = {};
  for (const part of new Intl.DateTimeFormat('en-CA', {
    timeZone: BEIJING_TIMEZONE,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hourCycle: 'h23',
  }).formatToParts(new Date(ms))) {
    if (part.type !== 'literal') parts[part.type] = part.value;
  }
  return parts;
}

export function displayDate(value) {
  if (value == null || value === '') return '—';
  const text = String(value).trim();
  if (/^t+m$/i.test(text)) return 'TTM';
  if (/^\d{8}$/.test(text)) return `${text.slice(0, 4)}-${text.slice(4, 6)}-${text.slice(6, 8)}`;
  if (/^\d{4}-\d{2}-\d{2}$/.test(text)) return text;
  const ms = parseTimestampMs(text);
  if (Number.isFinite(ms)) {
    const p = beijingParts(ms);
    return `${p.year}-${p.month}-${p.day} ${p.hour}:${p.minute}:${p.second}`;
  }
  return text;
}

export function formatQuoteTime(value, { compact = false, market = '', language = 'zh' } = {}) {
  if (value == null || value === '') return '—';
  const text = String(value).trim();
  if (/^\d{8}$/.test(text)) return `${text.slice(0, 4)}-${text.slice(4, 6)}-${text.slice(6, 8)}`;
  if (/^\d{4}-\d{2}-\d{2}$/.test(text)) return text;
  const ms = parseTimestampMs(text);
  if (!Number.isFinite(ms)) return displayDate(text);
  const p = beijingParts(ms);
  if (compact) return `${p.month}-${p.day} ${p.hour}:${p.minute}`;
  const full = `${p.year}-${p.month}-${p.day} ${p.hour}:${p.minute}:${p.second}`;
  const mkt = String(market || '').trim().toUpperCase();
  if (mkt === 'US' || mkt === 'GLOBAL' || mkt === 'FX') {
    return language === 'en' ? `${full} Beijing` : `${full} 北京时间`;
  }
  return full;
}

export function formatMetricStamp(item, language = 'zh') {
  const period = String(item?.period || '').trim();
  const en = language === 'en';
  if (period && item?.key !== 'forward_pe') {
    if (/^t+m$/i.test(period)) return 'TTM';
    if (period === '1y') return displayDate(item.as_of);
    return displayDate(period);
  }
  if (item?.period_unknown) {
    return item?.key === 'forward_pe'
      ? (en ? 'Forecast period unspecified' : '预测期间未提供')
      : (en ? 'Reporting period unspecified' : '报告期未提供');
  }
  return displayDate(item?.as_of);
}

export function researchBoundary(view, metrics = [], language = 'zh') {
  const en = language === 'en';
  const spec = RESEARCH[view] || RESEARCH.quality;
  if (view !== 'bank') return spec.boundary[en ? 1 : 0];
  const ready = (key) => metrics.some((metric) => metric.key === key && metric.available !== false && finiteNumber(metric.value) !== null);
  const present = ['nim', 'npl_ratio', 'provision_coverage', 'cet1'].filter(ready).length;
  if (present === 4) {
    return en
      ? 'A low PB is not automatically cheap. NIM, NPL, provision coverage and CET1 above follow their disclosed dates.'
      : '低 PB 不直接代表便宜。上方净息差、不良率、拨备覆盖率和核心一级资本充足率均已按披露日期列出。';
  }
  if (present > 0) {
    return en
      ? 'A low PB is not automatically cheap. Some of NIM, NPL, provision coverage and CET1 are still missing and need the disclosure filled in.'
      : '低 PB 不直接代表便宜。净息差、不良率、拨备覆盖率和核心一级资本充足率里还有缺项，缺的那几项仍需要补充披露。';
  }
  return spec.boundary[en ? 1 : 0];
}

const FUND_TYPES = {
  non_stock: ['非股票型', 'Non-equity'],
  stock: ['股票型', 'Equity'],
  hybrid: ['混合型', 'Hybrid'],
  bond: ['债券型', 'Bond'],
  money: ['货币型', 'Money market'],
  qdii: ['QDII', 'QDII'],
  etf: ['ETF', 'ETF'],
  index: ['指数型', 'Index'],
  fof: ['FOF', 'FOF'],
  reit: ['REIT', 'REIT'],
};

export function fundTypeLabel(value, language = 'zh') {
  const text = String(value || '').trim();
  if (!text) return '—';
  const mapped = FUND_TYPES[text.toLowerCase()];
  return mapped ? mapped[language === 'en' ? 1 : 0] : text;
}

const INDEX_NAMES = {
  '000001.SH': ['上证指数', 'SSE Composite'],
  '000016.SH': ['上证50', 'SSE 50'],
  '000300.SH': ['沪深300', 'CSI 300'],
  '000688.SH': ['科创50', 'STAR 50'],
  '000852.SH': ['中证1000', 'CSI 1000'],
  '000905.SH': ['中证500', 'CSI 500'],
  '399001.SZ': ['深证成指', 'SZSE Component'],
  '399006.SZ': ['创业板指', 'ChiNext'],
  '399673.SZ': ['创业板50', 'ChiNext 50'],
  HSI: ['恒生指数', 'Hang Seng'],
  HSTECH: ['恒生科技', 'Hang Seng TECH'],
};

export function formatBenchmark(value, language = 'zh') {
  const text = String(value || '').trim();
  if (!text) return '—';
  const embedded = text.toUpperCase().match(/\d{6}\.(?:SH|SZ)|HSTECH|HSI/);
  const known = INDEX_NAMES[embedded ? embedded[0] : text.toUpperCase()];
  if (!known) return text;
  if (text.includes(known[0]) || text.includes(known[1])) return text;
  return `${known[language === 'en' ? 1 : 0]}（${embedded ? embedded[0] : text}）`;
}

export function formatHoldingPeriod(value) {
  const text = String(value || '').trim();
  const quarter = text.toUpperCase().match(/^(\d{4})Q([1-4])$/);
  if (quarter) return `${quarter[1]}-${{ 1: '03-31', 2: '06-30', 3: '09-30', 4: '12-31' }[quarter[2]]}`;
  return displayDate(text);
}

export function formatScale(value, language = 'zh') {
  const text = String(value ?? '').trim();
  if (!text) return '—';
  if (/[亿万元%]/.test(text) || /100m|bn/i.test(text)) return text;
  const amount = finiteNumber(value);
  if (amount == null) return text;
  return language === 'en' ? `${amount} (CNY 100m)` : `${amount} 亿元`;
}

export function formatFact(key, value, language = 'zh') {
  if (value == null || value === '') return '—';
  if (key === 'scale') return formatScale(value, language);
  if (key === 'benchmark') return formatBenchmark(value, language);
  if (key === 'list_date' || key === 'trade_date') return displayDate(value);
  if (key === 'fund_type') return fundTypeLabel(value, language);
  if (typeof value === 'object') return Array.isArray(value) ? value.map((item) => typeof item === 'string' ? item : item.name || '').filter(Boolean).join('、') : value.name || '—';
  return String(value);
}

export function sessionDate(stamp, market) {
  const text = String(stamp || '').trim();
  if (!text) return '';
  if (/^\d{8}$/.test(text)) return `${text.slice(0, 4)}-${text.slice(4, 6)}-${text.slice(6, 8)}`;
  if (/^\d{4}-\d{2}-\d{2}$/.test(text)) return text;
  const ms = parseTimestampMs(text);
  if (!Number.isFinite(ms)) return '';
  const zone = marketTimezone(market);
  return new Intl.DateTimeFormat('en-CA', { timeZone: zone, year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date(ms));
}

function normalizePointDate(value) {
  const text = String(value || '').trim();
  if (!text) return '';
  if (/^\d{8}$/.test(text)) return `${text.slice(0, 4)}-${text.slice(4, 6)}-${text.slice(6, 8)}`;
  if (/^\d{4}-\d{2}-\d{2}/.test(text)) return text.slice(0, 10);
  return text;
}

function sortSeriesPoints(points) {
  const byDate = new Map();
  for (const point of Array.isArray(points) ? points : []) {
    const day = normalizePointDate(point?.date);
    if (!day) continue;
    byDate.set(day, { ...point, date: day });
  }
  return Array.from(byDate.entries())
    .sort(([left], [right]) => left.localeCompare(right))
    .map(([, point]) => point);
}

export function applyLiveCandle(points, quote, market) {
  const price = finiteNumber(quote?.price);
  const rows = sortSeriesPoints(points);
  if (!quote?.available || price == null || price <= 0) return rows;
  const day = sessionDate(quote.as_of, market);
  if (!day) return rows;
  const open = finiteNumber(quote.open) > 0 ? finiteNumber(quote.open) : price;
  const high = Math.max(finiteNumber(quote.high) > 0 ? finiteNumber(quote.high) : price, open, price);
  const low = Math.min(finiteNumber(quote.low) > 0 ? finiteNumber(quote.low) : price, open, price);
  const candle = { date: day, value: price, open, high, low, close: price, live: true };
  if (!rows.length || day > rows[rows.length - 1].date) return [...rows, candle];
  if (rows[rows.length - 1].date !== day) return rows;
  const last = rows[rows.length - 1];
  const previousOpen = finiteNumber(last.open) > 0 ? finiteNumber(last.open) : open;
  const previousHigh = finiteNumber(last.high) > 0 ? finiteNumber(last.high) : price;
  const previousLow = finiteNumber(last.low) > 0 ? finiteNumber(last.low) : price;
  rows[rows.length - 1] = { ...last, value: price, close: price, open: previousOpen, high: Math.max(previousHigh, high, price), low: Math.min(previousLow, low, price), live: true };
  return rows;
}

export function chartBars(points) {
  return sortSeriesPoints(points).flatMap((point) => {
    const close = finiteNumber(point?.close ?? point?.value);
    if (close == null || close <= 0) return [];
    const open = finiteNumber(point?.open) > 0 ? finiteNumber(point.open) : close;
    const high = Math.max(finiteNumber(point?.high) > 0 ? finiteNumber(point.high) : close, open, close);
    const low = Math.min(finiteNumber(point?.low) > 0 ? finiteNumber(point.low) : close, open, close);
    return [{ date: point.date, open, high, low, close, live: Boolean(point.live) }];
  });
}

const CHART_PLOT = { left: 68, right: 728, top: 24, bottom: 214, width: 752, height: 312 };
const CHART_GAP_DAYS = 14;

function chartDayGap(previous, next) {
  const start = Date.parse(`${previous}T00:00:00Z`);
  const end = Date.parse(`${next}T00:00:00Z`);
  if (!Number.isFinite(start) || !Number.isFinite(end)) return 0;
  return Math.abs(end - start) / 86400000;
}

/** Y domain covers every wick and any latest print passed in. */
export function chartScale(bars, extras = []) {
  const values = [];
  for (const bar of bars || []) {
    for (const key of ['open', 'high', 'low', 'close']) {
      const n = finiteNumber(bar?.[key]);
      if (n != null && n > 0) values.push(n);
    }
  }
  for (const extra of extras) {
    const n = finiteNumber(extra);
    if (n != null && n > 0) values.push(n);
  }
  if (!values.length) return null;
  const low = Math.min(...values);
  const high = Math.max(...values);
  const spread = high - low || Math.abs(high) * 0.02 || 1;
  const yMin = low - spread * 0.12;
  const yMax = high + spread * 0.12;
  const span = CHART_PLOT.bottom - CHART_PLOT.top;
  return {
    ...CHART_PLOT,
    yMin,
    yMax,
    yOf: (v) => CHART_PLOT.bottom - ((v - yMin) / (yMax - yMin)) * span,
  };
}

/** A long hole stays a gap. Connecting it would read as a crash. */
export function chartSegments(bars, maxGapDays = CHART_GAP_DAYS) {
  const segments = [];
  let current = [];
  let previous = null;
  (bars || []).forEach((bar, index) => {
    if (previous && chartDayGap(previous.date, bar.date) > maxGapDays) {
      if (current.length) segments.push(current);
      current = [];
    }
    current.push({ ...bar, index });
    previous = bar;
  });
  if (current.length) segments.push(current);
  return segments;
}

export function peersHeading(language = 'zh') {
  if (language === 'en') {
    return {
      title: 'High and low valuation examples in the industry',
      eyebrow: 'VALUATION SAMPLES',
    };
  }
  return { title: '行业里估值偏高或偏低的例子', eyebrow: '估值样本' };
}

export function seriesStyle(history, bars) {
  if (history?.basis === 'unit_nav' || history?.style === 'line') return 'line';
  if (history?.style === 'candle') return 'candle';
  const ranged = (bars || []).filter((bar) => bar.high !== bar.low || bar.open !== bar.close);
  return ranged.length >= 2 ? 'candle' : 'line';
}

export function dedupeFinancialRows(rows) {
  return (rows || []).map((row) => {
    const seen = new Map();
    for (const value of row.values || []) {
      const key = displayDate(value?.period);
      if (!key || key === '—') continue;
      if (!seen.has(key)) seen.set(key, value);
    }
    return { ...row, values: [...seen.values()] };
  });
}
