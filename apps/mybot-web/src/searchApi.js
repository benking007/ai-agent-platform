import { request } from './api.js';

export const searchApi = {
  search: ({ query = '', kind = 'all', offset = 0, signal } = {}) => {
    const params = new URLSearchParams({ q: query.trim().slice(0, 120), kind, offset: String(offset), limit: '12' });
    return request(`/api/mybot-search?${params}`, { signal });
  },
  analysis: (runId, signal) => request(`/api/mybot-search/analysis/${encodeURIComponent(runId)}`, { signal }),
};
