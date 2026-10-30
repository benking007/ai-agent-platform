import { request, uploadRequest } from '../../api.js';
export function botSkillsApi(botId) {
  const base = `/api/mybots/${encodeURIComponent(botId)}/skills`;
  return {
    list: (signal) => request(base, { signal }), detail: (id) => request(`${base}/${id}`),
    create: (body) => request(base, { method: 'POST', body }),
    edit: (id, body) => request(`${base}/${id}/versions`, { method: 'POST', body }),
    review: (id, version_id) => request(`${base}/${id}/review`, { method: 'POST', body: { version_id } }),
    activate: (id, version_id) => request(`${base}/${id}/activate`, { method: 'POST', body: { version_id } }),
    disable: (id) => request(`${base}/${id}/disable`, { method: 'POST' }),
    remove: (id) => request(`${base}/${id}`, { method: 'DELETE' }),
    upload: (file) => uploadRequest(`${base}/upload`, file),
    generate: (text) => request(`${base}/actions/generate`, { method: 'POST', body: { request: text } }),
    policy: (signal) => request(`${base}/policy`, { signal }),
    savePolicy: (body) => request(`${base}/policy`, { method: 'PUT', body }),
  };
}
