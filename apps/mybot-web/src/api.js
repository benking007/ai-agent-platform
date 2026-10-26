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
  captcha: () => request('/api/auth/captcha'),
  login: ({ email, password, captcha_id, captcha_text }) => request('/api/auth/login', {
    method: 'POST',
    body: { email, password, captcha_id, captcha_text },
  }),
  loginCode: ({ email, captcha_id, captcha_text }) => request('/api/auth/login/code', {
    method: 'POST',
    body: { email, captcha_id, captcha_text },
  }),
  loginCodeVerify: ({ email, code }) => request('/api/auth/login/code/verify', {
    method: 'POST',
    body: { email, code },
  }),
};

export const mybotsApi = {
  list: () => request('/api/mybots'),
  create: (body) => request('/api/mybots', { method: 'POST', body }),
  update: (botId, body) => request(`/api/mybots/${encodeURIComponent(botId)}`, {
    method: 'PATCH',
    body,
  }),
  runs: (botId) => request(`/api/mybots/${encodeURIComponent(botId)}/runs`),
  peerThread: (botId, callId) => request(
    `/api/mybots/${encodeURIComponent(botId)}/deliveries/${encodeURIComponent(callId)}/thread`,
  ),
  send: (botId, text) => request(`/api/mybots/${encodeURIComponent(botId)}/messages`, {
    method: 'POST',
    body: { text },
  }),
};

/** 对话提案确认走 myfund 自动化任务：创建 pending_approval，再 approve / reject。 */
export const automationsApi = {
  list: () => request('/api/automations'),
  create: (body) => request('/api/automations', { method: 'POST', body }),
  approve: (id) => request(`/api/automations/${encodeURIComponent(id)}/approve`, {
    method: 'POST',
    body: {},
  }),
  reject: (id, reason) => request(`/api/automations/${encodeURIComponent(id)}/reject`, {
    method: 'POST',
    body: reason ? { reason } : {},
  }),
};
