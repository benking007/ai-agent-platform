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
