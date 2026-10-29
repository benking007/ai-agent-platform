import { consumeSseBuffer, isStreamAbort } from './lib/liveStream.js';
import { clearRunTails } from './lib/runHistory.js';

const TOKEN_KEY = 'mybot_token';

export function getToken() {
  try {
    return localStorage.getItem(TOKEN_KEY) || '';
  } catch {
    return '';
  }
}

export function setToken(token) {
  const next = token || '';
  let previous = '';
  try {
    previous = localStorage.getItem(TOKEN_KEY) || '';
  } catch {
    previous = '';
  }
  if (next) localStorage.setItem(TOKEN_KEY, next);
  else localStorage.removeItem(TOKEN_KEY);
  if (next !== previous) clearRunTails();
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

async function readError(response) {
  const text = await response.text();
  let detail = text;
  try {
    detail = JSON.parse(text)?.detail || text;
  } catch {
    detail = text;
  }
  const message = typeof detail === 'string' && detail ? detail : `请求失败（${response.status}）`;
  const error = new Error(message);
  error.status = response.status;
  throw error;
}

async function binaryRequest(path) {
  const headers = { Accept: '*/*' };
  const token = getToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  const response = await fetch(path, { headers });
  if (!response.ok) await readError(response);
  return response.blob();
}

async function uploadRequest(path, file) {
  const headers = { Accept: 'application/json' };
  const token = getToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  const form = new FormData();
  form.append('file', file, file?.name || 'file');
  const response = await fetch(path, { method: 'POST', headers, body: form });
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
  get: (botId) => request(`/api/mybots/${encodeURIComponent(botId)}`),
  create: (body) => request('/api/mybots', { method: 'POST', body }),
  update: (botId, body) => request(`/api/mybots/${encodeURIComponent(botId)}`, {
    method: 'PATCH',
    body,
  }),
  runs: (botId, { limit, beforeId } = {}) => {
    const params = new URLSearchParams();
    if (limit != null && limit !== '') params.set('limit', String(limit));
    if (beforeId != null && beforeId !== '') params.set('before_id', String(beforeId));
    const query = params.toString();
    return request(`/api/mybots/${encodeURIComponent(botId)}/runs${query ? `?${query}` : ''}`);
  },
  peerThread: (botId, callId) => request(
    `/api/mybots/${encodeURIComponent(botId)}/deliveries/${encodeURIComponent(callId)}/thread`,
  ),
  expertCalls: (botId, { limit, cursor } = {}) => {
    const params = new URLSearchParams();
    if (limit != null && limit !== '') params.set('limit', String(limit));
    if (cursor != null && cursor !== '') params.set('cursor', String(cursor));
    const query = params.toString();
    return request(
      `/api/mybots/${encodeURIComponent(botId)}/expert-calls${query ? `?${query}` : ''}`,
    );
  },
  expertCallStats: (botId) => request(
    `/api/mybots/${encodeURIComponent(botId)}/expert-calls/stats`,
  ),
  confirmTaskApproval: (botId, approvalId) => request(
    `/api/mybots/${encodeURIComponent(botId)}/task-approvals/${encodeURIComponent(approvalId)}/confirm`,
    { method: 'POST', body: {} },
  ),
  cancelTaskApproval: (botId, approvalId) => request(
    `/api/mybots/${encodeURIComponent(botId)}/task-approvals/${encodeURIComponent(approvalId)}/cancel`,
    { method: 'POST', body: {} },
  ),
  schedules: (botId) => request(`/api/mybots/${encodeURIComponent(botId)}/schedules`),
  memos: (botId, { includeExpired } = {}) => {
    const params = new URLSearchParams();
    if (includeExpired) params.set('include_expired', 'true');
    const query = params.toString();
    return request(`/api/mybots/${encodeURIComponent(botId)}/memos${query ? `?${query}` : ''}`);
  },
  memoPreview: (botId) => request(`/api/mybots/${encodeURIComponent(botId)}/memos/preview`),
  deleteMemo: (botId, memoId) => request(
    `/api/mybots/${encodeURIComponent(botId)}/memos/${encodeURIComponent(memoId)}`,
    { method: 'DELETE' },
  ),
  updateSchedule: (botId, taskId, body) => request(
    `/api/mybots/${encodeURIComponent(botId)}/schedules/${encodeURIComponent(taskId)}`,
    { method: 'PATCH', body },
  ),
  library: (botId) => request(`/api/mybots/${encodeURIComponent(botId)}/library`),
  libraryItem: (botId, itemId) => request(
    `/api/mybots/${encodeURIComponent(botId)}/library/${encodeURIComponent(itemId)}`,
  ),
  libraryFile: (botId, itemId) => binaryRequest(
    `/api/mybots/${encodeURIComponent(botId)}/library/${encodeURIComponent(itemId)}/file`,
  ),
  upload: (botId, file) => uploadRequest(
    `/api/mybots/${encodeURIComponent(botId)}/upload`,
    file,
  ),
  fileBlob: (botId, fileId) => binaryRequest(
    `/api/mybots/${encodeURIComponent(botId)}/uploads/${encodeURIComponent(fileId)}`,
  ),
  send: (botId, text, attachments) => {
    const body = { text: text || '' };
    if (Array.isArray(attachments) && attachments.length) body.attachments = attachments;
    return request(`/api/mybots/${encodeURIComponent(botId)}/messages`, {
      method: 'POST',
      body,
    });
  },
  stream: (botId, runId, options) => streamRun(botId, runId, options),
  events: (options) => streamUserEvents(options),
  pushState: () => request('/api/mybots/push'),
  savePushSubscription: (body) => request('/api/mybots/push/subscription', {
    method: 'PUT',
    body,
  }),
  deletePushSubscription: (endpoint) => request('/api/mybots/push/subscription', {
    method: 'DELETE',
    body: { endpoint },
  }),
  setPushPref: (body) => request('/api/mybots/push', { method: 'PATCH', body }),
};

async function readSseResponse(response, onEvent) {
  if (!response.body || typeof response.body.getReader !== 'function') {
    throw new Error('浏览器不支持流式读取');
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const consumed = consumeSseBuffer(buffer);
    buffer = consumed.rest;
    consumed.events.forEach((event) => onEvent?.(event));
  }
  if (buffer.trim()) {
    const tail = consumeSseBuffer(`${buffer}\n\n`);
    tail.events.forEach((event) => onEvent?.(event));
  }
}

function sseError(response, text) {
  let detail = text;
  try {
    detail = JSON.parse(text)?.detail || text;
  } catch {
    detail = text;
  }
  const error = new Error(typeof detail === 'string' && detail ? detail : `请求失败（${response.status}）`);
  error.status = response.status;
  return error;
}

export async function streamRun(botId, runId, { signal, onEvent, after = 0 } = {}) {
  try {
    const headers = { Accept: 'text/event-stream' };
    const token = getToken();
    if (token) headers.Authorization = `Bearer ${token}`;
    if (after) headers['Last-Event-ID'] = String(after);
    const response = await fetch(
      `/api/mybots/${encodeURIComponent(botId)}/runs/${encodeURIComponent(runId)}/stream?after=${encodeURIComponent(after || 0)}`,
      { headers, signal },
    );
    if (signal?.aborted) return;
    if (!response.ok) throw sseError(response, await response.text());
    await readSseResponse(response, onEvent);
  } catch (err) {
    if (isStreamAbort(err, signal)) return;
    throw err;
  }
}

/** 登录后的用户级订阅。与当前打开哪个 bot 无关，解析方式和单条 run 流相同。 */
export async function streamUserEvents({ signal, onEvent, onOpen, after = 0 } = {}) {
  try {
    const headers = { Accept: 'text/event-stream' };
    const token = getToken();
    if (token) headers.Authorization = `Bearer ${token}`;
    if (after) headers['Last-Event-ID'] = String(after);
    const response = await fetch(
      `/api/mybots/events?after=${encodeURIComponent(after || 0)}`,
      { headers, signal },
    );
    if (signal?.aborted) return;
    if (!response.ok) throw sseError(response, await response.text());
    onOpen?.({
      gap: response.headers.get('X-Mybot-Events-Gap') === '1',
      cursor: Number(response.headers.get('X-Mybot-Events-Cursor') || 0) || 0,
    });
    await readSseResponse(response, onEvent);
  } catch (err) {
    if (isStreamAbort(err, signal)) return;
    throw err;
  }
}

const connectionListeners = new Set();

export function subscribeConnections(listener) {
  connectionListeners.add(listener);
  return () => connectionListeners.delete(listener);
}

export function notifyConnectionsChanged() {
  connectionListeners.forEach((listener) => {
    try {
      listener();
    } catch {
      /* 侧栏计数失败不影响连接页 */
    }
  });
}

export const connectorsApi = {
  catalog: () => request('/api/connectors/catalog'),
  connections: () => request('/api/connectors/connections'),
  connect: (slug, token, extra) => request('/api/connectors/connections', {
    method: 'POST',
    body: { slug, token, ...(extra || {}) },
  }),
  disconnect: (slug) => request(`/api/connectors/connections/${encodeURIComponent(slug)}`, {
    method: 'DELETE',
  }),
  oauthStart: (slug, apps) => request('/api/connectors/oauth/start', {
    method: 'POST',
    body: Array.isArray(apps) ? { slug, apps } : { slug },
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
