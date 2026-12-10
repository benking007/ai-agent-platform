import { request } from '../../api.js';
import { isFundItem } from './utils.js';

function query(values) {
  const params = new URLSearchParams();
  Object.entries(values).forEach(([key, value]) => { if (value != null && value !== '') params.set(key, value); });
  return `?${params}`;
}

const LISTED_CN_EXCHANGES = new Set(['SH', 'SZ', 'BJ', 'XSHG', 'XSHE', 'SSE', 'SZSE', 'BSE']);

/** A-share / listed ETF callers often pass market=SH; MyFund identity expects CN. */
export function instrumentQueryMarket(target) {
  const market = String(target?.market || '').toUpperCase();
  const exchange = String(target?.exchange || '').toUpperCase();
  const listedCn = target?.type === 'stock' || target?.type === 'etf'
    || (target?.type === 'fund' && LISTED_CN_EXCHANGES.has(exchange));
  if (listedCn && (!market || ['SH', 'SZ', 'BJ', 'A', 'ASHARE', 'CN-A'].includes(market))) {
    return 'CN';
  }
  return target?.market;
}

// Same account-owned APIs and security identity as myfund, using the mybot JWT.
export const investmentApi = {
  context: (signal) => request('/api/user/investment-context?limit=100', { signal }),
  profile: (signal) => request('/api/user/investment-profile', { signal }),
  saveProfile: (body) => request('/api/user/investment-profile', { method: 'PATCH', body }),
  groups: (signal) => request('/api/watchlist/groups', { signal }),
  createGroup: (name) => request('/api/watchlist/groups', { method: 'POST', body: { name } }),
  items: (groupId, signal) => request(`/api/watchlist${query({ group_id: groupId })}`, { signal }),
  quotes: (groupId, signal) => request(`/api/watchlist/quotes${query({ group_id: groupId, type: 'stock,hk,us,fund' })}`, { signal }),
  funds: (groupId, signal) => request(`/api/watchlist/funds${query({ group_id: groupId })}`, { signal }),
  search: (text, funds, signal) => request(`/api/search/local${query({ q: text, limit: 12, type: funds ? 'fund' : undefined })}`, { signal }),
  add: (body) => request('/api/watchlist', { method: 'POST', body }),
  remove: (id) => request(`/api/watchlist/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  instrument: (section, target, signal, range) => request(`/api/instruments/${section}${query({ symbol: target.symbol, type: target.type, market: instrumentQueryMarket(target), exchange: target.exchange, range })}`, { signal }),
};

export async function loadQuotes(groupId, signal, items = [], api = investmentApi) {
  const metals = items.filter((item) => item.type === 'metal');
  // OTC funds are priced by NAV; a realtime row for their bare code is another instrument.
  const otcFunds = new Set(items.filter(isFundItem).map((item) => String(item.id)));
  const results = await Promise.allSettled([api.quotes(groupId, signal), api.funds(groupId, signal), ...metals.map(async (item) => {
    const value = await api.instrument('quote', item, signal);
    if (!value.quote?.available) throw new Error('Quote unavailable');
    return { items: [{ id: item.id, price: value.quote.price, change_pct: value.quote.change_pct, as_of: value.quote.as_of, updated_at: value.quote.as_of }] };
  })]);
  const rows = results.flatMap((result, index) => {
    if (result.status !== 'fulfilled') return [];
    const list = Array.isArray(result.value?.items) ? result.value.items : [];
    return index === 0 ? list.filter((row) => !otcFunds.has(String(row.id))) : list;
  });
  return { quotes: Object.fromEntries(rows.map((row) => [row.id, row])), error: results.find((result) => result.status === 'rejected')?.reason || null };
}
