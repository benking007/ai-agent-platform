import { request } from '../../api.js';

function query(values) {
  const params = new URLSearchParams();
  Object.entries(values).forEach(([key, value]) => { if (value != null && value !== '') params.set(key, value); });
  return `?${params}`;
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
};

export async function loadQuotes(groupId, signal) {
  const results = await Promise.allSettled([investmentApi.quotes(groupId, signal), investmentApi.funds(groupId, signal)]);
  const rows = results.filter((result) => result.status === 'fulfilled').flatMap((result) => result.value?.items || []);
  return { quotes: Object.fromEntries(rows.map((row) => [row.id, row])), error: results.find((result) => result.status === 'rejected')?.reason || null };
}
