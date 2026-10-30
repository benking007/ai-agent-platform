// Same-origin requests always use the active mybot account.
import { request, getToken } from '../../../api.js';

async function call(path, options = {}) {
  const controller = options.timeoutMs ? new AbortController() : null;
  const timer = controller ? setTimeout(() => controller.abort(), options.timeoutMs) : null;
  try { return await request(`/api${path}`, { ...options, signal: controller?.signal || options.signal }); }
  finally { if (timer) clearTimeout(timer); }
}
export const api = {
  get: (path, options) => call(path, options),
  post: (path, body, options) => call(path, { ...options, method: 'POST', body }),
  patch: (path, body) => call(path, { method: 'PATCH', body }),
  del: (path) => call(path, { method: 'DELETE' }),
};
export function readCachedUser() {
  try {
    const payload = getToken().split('.')[1];
    return JSON.parse(new TextDecoder().decode(Uint8Array.from(atob(payload.replace(/-/g, '+').replace(/_/g, '/')), (c) => c.charCodeAt(0))));
  } catch { return {}; }
}
export const channelsApi = {
  list: () => api.get('/channels'),
  create: (payload) => api.post('/channels', payload),
  update: (id, payload) => api.patch(`/channels/${encodeURIComponent(id)}`, payload),
  test: (id) => api.post(`/channels/${encodeURIComponent(id)}/test`, {}),
  bindStart: (id) => api.post(`/channels/${encodeURIComponent(id)}/bind-start?surface=mybot`, {}),
  bindStatus: (id) => api.get(`/channels/${encodeURIComponent(id)}/bind-status`),
  qqConnectStart: (id) => api.post(`/channels/${encodeURIComponent(id)}/qq-connect/start`, {}),
  qqConnectStatus: (id) => api.get(`/channels/${encodeURIComponent(id)}/qq-connect/status`),
  feishuConnectStart: (id) => api.post(`/channels/${encodeURIComponent(id)}/feishu-connect/start`, {}),
  feishuConnectStatus: (id) => api.get(`/channels/${encodeURIComponent(id)}/feishu-connect/status`),
  telegramConnectStart: (id, botToken) =>
    api.post(`/channels/${encodeURIComponent(id)}/telegram-connect/start`, { bot_token: botToken }),
  telegramConnectStatus: (id) => api.get(`/channels/${encodeURIComponent(id)}/telegram-connect/status`),
  unbind: (id, bindingId) =>
    api.post(`/channels/${encodeURIComponent(id)}/unbind`, { binding_id: bindingId }),
};
