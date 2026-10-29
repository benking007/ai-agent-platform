import { getToken } from '../api.js';
import { translate } from './i18n.js';

async function request(path, { method = 'GET', body } = {}) {
  const headers = { Accept: 'application/json' };
  const token = getToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const response = await fetch(path, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await response.text();
  let data = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = { detail: text };
    }
  }
  if (!response.ok) {
    const detail = data?.detail;
    const message = typeof detail === 'string' ? detail : translate('api.requestFailed', { status: response.status });
    throw new Error(message);
  }
  return data;
}

export const chatApi = {
  session: (sessionId) => request(`/api/chat/sessions/${encodeURIComponent(sessionId)}`),
};

export const sharesApi = {
  create: (payload) => request('/api/shares', { method: 'POST', body: payload }),
};
