export const PROFILE_FIELDS = ['investment_goal', 'risk_preference', 'focus_areas', 'analysis_habits'];
const LISTED_FUND_EXCHANGES = new Set(['SH', 'SZ', 'XSHG', 'XSHE', 'SSE', 'SZSE']);

// Keep myfund's split: exchange-listed ETFs appear in stocks, OTC funds in funds.
export function isFundItem(item) {
  return item?.type === 'fund' && !LISTED_FUND_EXCHANGES.has(String(item.exchange || '').toUpperCase());
}
export function isInvestmentItem(item) { return ['stock', 'hk', 'us', 'fund', 'etf', 'metal'].includes(item?.type); }
export function emptyProfile(source = {}) { return Object.fromEntries(PROFILE_FIELDS.map((key) => [key, typeof source[key] === 'string' ? source[key] : ''])); }
export function profileCount(source) { return PROFILE_FIELDS.filter((key) => source?.[key]?.trim()).length; }
export function profileChanged(a, b) { return PROFILE_FIELDS.some((key) => (a?.[key] || '').trim() !== (b?.[key] || '').trim()); }
export function finiteNumber(value) {
  if (value == null || value === '' || typeof value === 'boolean') return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}
export function formatChange(value) {
  const number = finiteNumber(value);
  return number === null ? '—' : `${number > 0 ? '+' : ''}${number.toFixed(2)}%`;
}
// Display precision only: retain the original quote for calculations and charts.
export function formatQuoteValue(value, unit = 'price', language = 'zh') {
  const number = finiteNumber(value);
  const decimals = unit === 'nav' ? 4 : 2;
  return number === null ? '—' : number.toLocaleString(language === 'en' ? 'en-US' : 'zh-CN', {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });
}
export function formatPrice(item, quote, language) {
  const nav = isFundItem(item);
  return formatQuoteValue(nav ? (quote?.nav_current ?? quote?.unit_nav ?? quote?.nav) : quote?.price, nav ? 'nav' : 'price', language);
}
export function marketLabel(item) { return item.type === 'us' ? 'US' : item.type === 'hk' ? 'HK' : item.market || 'CN'; }

export function usableSearchResults(rows, funds, query = '') {
  const result = (rows || []).filter((item) => isInvestmentItem(item) && isFundItem(item) === funds);
  if (!funds && /^(黄金|国际黄金|伦敦金|gold|xauusd)$/i.test(query.trim()) && !result.some((r) => r.type === 'metal' && (r.code || r.symbol) === 'XAUUSD')) result.push({ code: 'XAUUSD', name: 'XAUUSD', type: 'metal', market: 'GLOBAL' });
  return result;
}

// myfund also accepts a six-digit OTC fund code when directory search is empty.
export function fundCodeFallback(rows, query, funds, searching) {
  const code = String(query || '').trim();
  if (!funds || searching || !/^\d{6}$/.test(code) || rows.some((row) => row.code === code)) return rows;
  return [...rows, { code, name: '', type: 'fund', market: 'CN' }];
}

/** Keep a valid selection; otherwise the default group, then the first group. */
export function preferredWatchlistGroup(groups, currentId) {
  const list = Array.isArray(groups) ? groups : [];
  if (currentId != null && currentId !== '' && list.some((group) => String(group.id) === String(currentId))) return currentId;
  return (list.find((group) => group.is_default) || list[0])?.id || '';
}

export function watchlistKey(item) {
  const market = marketLabel(item).toUpperCase();
  let symbol = String(item.symbol || item.code || '').toUpperCase();
  if (market === 'CN') symbol = symbol.replace(/^(SH|SZ|BJ)(?=\d)/, '').replace(/\.(SH|SZ|BJ)$/, '');
  if (market === 'HK') symbol = symbol.replace(/^HK(?=\d)/, '').replace(/\.HK$/, '').padStart(5, '0');
  if (market === 'US') symbol = symbol.replace(/\.US$/, '');
  return `${isFundItem(item) ? 'fund' : market}:${symbol}`;
}
