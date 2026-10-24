const TOKEN_KEY = 'mybot_token';

export function getToken() {
  try {
    return localStorage.getItem(TOKEN_KEY) || '';
  } catch {
    return '';
  }
}

export function setToken(token) {
  if (token) localStorage.setItem(TOKEN_KEY, token);
  else localStorage.removeItem(TOKEN_KEY);
}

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
    const message = typeof detail === 'string' ? detail : `请求失败（${response.status}）`;
    const error = new Error(message);
    error.status = response.status;
    throw error;
  }
  return data;
}

export const authApi = {
  login: (email, password) => request('/api/auth/login', {
    method: 'POST',
    body: { email, password },
  }),
};

export const mybotsApi = {
  list: () => request('/api/mybots'),
  create: (body) => request('/api/mybots', { method: 'POST', body }),
  runs: (botId) => request(`/api/mybots/${encodeURIComponent(botId)}/runs`),
  send: (botId, text) => request(`/api/mybots/${encodeURIComponent(botId)}/messages`, {
    method: 'POST',
    body: { text },
  }),
};
