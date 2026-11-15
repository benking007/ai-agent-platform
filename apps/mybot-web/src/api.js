import { translate } from './lib/i18n.js';
import { consumeSseBuffer, isStreamAbort, networkStallError } from './lib/liveStream.js';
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

function throwIfNetworkAbort(err, signal) {
  if (signal?.reason?.recoverableNetwork) throw signal.reason;
  throw err;
}

export async function request(path, { method = 'GET', body, signal } = {}) {
  const headers = { Accept: 'application/json' };
  const token = getToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  if (!['GET', 'HEAD'].includes(method)) headers['Idempotency-Key'] = globalThis.crypto?.randomUUID?.() || `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  let response;
  try {
    response = await fetch(path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal,
    });
  } catch (err) {
    throwIfNetworkAbort(err, signal);
  }
  const text = await response.text();
  let data = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = { detail: text };
    }
  }
  let status = response.status;
  let ok = response.ok;
  if (status === 202 && data?.service_command) {
    const id = data.service_command.id;
    const pollPath = `/api/v1/service-commands/${id}`;
    if (!/^[a-f0-9-]{36}$/.test(id) || data.service_command.poll_path !== pollPath) throw new Error(translate('api.requestFailed', { status: 503 }));
    const deadline = Date.now() + 25 * 60 * 1000;
    while (true) {
      const polled = (await request(pollPath, { signal }))?.service_command;
      if (polled?.id !== id) throw new Error(translate('api.requestFailed', { status: 503 }));
      if (polled.result) {
        status = Number(polled.result.status);
        ok = status >= 200 && status < 300;
        data = polled.result.body;
        break;
      }
      if (Date.now() >= deadline) throw new Error(translate('api.requestFailed', { status: 503 }));
      await new Promise((resolve, reject) => {
        if (signal?.aborted) { reject(signal.reason || new DOMException('Aborted', 'AbortError')); return; }
        const onAbort = () => { clearTimeout(timer); reject(signal.reason || new DOMException('Aborted', 'AbortError')); };
        const timer = setTimeout(() => { signal?.removeEventListener('abort', onAbort); resolve(); }, 1000);
        signal?.addEventListener('abort', onAbort, { once: true });
      });
    }
  }
  if (!ok) {
    const detail = data?.detail;
    const message = typeof detail === 'string' ? detail : typeof detail?.message === 'string' ? detail.message : translate('api.requestFailed', { status });
    const error = new Error(message);
    error.status = status;
    error.detail = detail;
    error.data = data;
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
  const message = typeof detail === 'string' && detail ? detail : translate('api.requestFailed', { status: response.status });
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

export async function uploadRequest(path, file, { signal } = {}) {
  const headers = { Accept: 'application/json' };
  const token = getToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  const form = new FormData();
  form.append('file', file, file?.name || 'file');
  let response;
  try {
    response = await fetch(path, { method: 'POST', headers, body: form, signal });
  } catch (err) {
    throwIfNetworkAbort(err, signal);
  }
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
  register: ({ email, password, password_confirm, captcha_id, captcha_text, timezone }) => request('/api/auth/register', {
    method: 'POST',
    body: { email, password, password_confirm, captcha_id, captcha_text, timezone },
  }),
  registerVerify: ({ email, code, register_token }) => request('/api/auth/register/verify', {
    method: 'POST',
    body: { email, code, register_token },
  }),
};

export const mybotsApi = {
  frameworks: (botId, options) => request(`/api/mybots/${encodeURIComponent(botId)}/frameworks`, options),
  list: () => request('/api/mybots'),
  get: (botId) => request(`/api/mybots/${encodeURIComponent(botId)}`),
  create: (body) => request('/api/mybots', { method: 'POST', body }),
  delete: (botId) => request(`/api/mybots/${encodeURIComponent(botId)}`, { method: 'DELETE' }),
  update: (botId, body) => request(`/api/mybots/${encodeURIComponent(botId)}`, {
    method: 'PATCH',
    body,
  }),
  runs: (botId, { limit, beforeId, signal } = {}) => {
    const params = new URLSearchParams();
    if (limit != null && limit !== '') params.set('limit', String(limit));
    if (beforeId != null && beforeId !== '') params.set('before_id', String(beforeId));
    const query = params.toString();
    return request(`/api/mybots/${encodeURIComponent(botId)}/runs${query ? `?${query}` : ''}`, { signal });
  },
  runPlan: (botId, runId, { signal } = {}) => request(
    `/api/mybots/${encodeURIComponent(botId)}/runs/${encodeURIComponent(runId)}/plan`, { signal },
  ),
  controlRun: (botId, runId, body, { signal } = {}) => request(
    `/api/mybots/${encodeURIComponent(botId)}/runs/${encodeURIComponent(runId)}/control`,
    { method: 'POST', body, signal },
  ),
  cancelRun: (botId, runId, { signal } = {}) => request(
    '/api/mybots/' + encodeURIComponent(botId) + '/runs/' + encodeURIComponent(runId) + '/cancel',
    { method: 'POST', body: {}, signal },
  ),
  peerThread: (botId, callId) => request(
    `/api/mybots/${encodeURIComponent(botId)}/deliveries/${encodeURIComponent(callId)}/thread`,
  ),
  confirmTaskApproval: (botId, approvalId) => request(
    `/api/mybots/${encodeURIComponent(botId)}/task-approvals/${encodeURIComponent(approvalId)}/confirm`,
    { method: 'POST', body: {} },
  ),
  cancelTaskApproval: (botId, approvalId) => request(
    `/api/mybots/${encodeURIComponent(botId)}/task-approvals/${encodeURIComponent(approvalId)}/cancel`,
    { method: 'POST', body: {} },
  ),
  approveToolApproval: (botId, approvalId, { remember = false } = {}) => request(
    `/api/mybots/${encodeURIComponent(botId)}/tool-approvals/${encodeURIComponent(approvalId)}/approve`,
    { method: 'POST', body: { remember: Boolean(remember) } },
  ),
  rejectToolApproval: (botId, approvalId, { remember = false } = {}) => request(
    `/api/mybots/${encodeURIComponent(botId)}/tool-approvals/${encodeURIComponent(approvalId)}/reject`,
    { method: 'POST', body: { remember: Boolean(remember) } },
  ),
  toolApprovals: (botId, { status = 'pending', signal } = {}) => request(
    `/api/mybots/${encodeURIComponent(botId)}/tool-approvals?status=${encodeURIComponent(status)}`, { signal },
  ),
  approvalPolicy: (botId, { signal } = {}) => request(
    `/api/mybots/${encodeURIComponent(botId)}/approval-policy`, { signal },
  ),
  saveApprovalPolicy: (botId, body) => request(
    `/api/mybots/${encodeURIComponent(botId)}/approval-policy`, { method: 'PUT', body },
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
  routineWebhook: (botId, taskId) => request(
    `/api/mybots/${encodeURIComponent(botId)}/routines/${encodeURIComponent(taskId)}/webhook`,
  ),
  issueRoutineWebhook: (botId, taskId) => request(
    `/api/mybots/${encodeURIComponent(botId)}/routines/${encodeURIComponent(taskId)}/webhook`,
    { method: 'POST', body: {} },
  ),
  updateRoutineWebhook: (botId, taskId, body) => request(
    `/api/mybots/${encodeURIComponent(botId)}/routines/${encodeURIComponent(taskId)}/webhook`,
    { method: 'PATCH', body },
  ),
  deleteRoutineWebhook: (botId, taskId) => request(
    `/api/mybots/${encodeURIComponent(botId)}/routines/${encodeURIComponent(taskId)}/webhook`,
    { method: 'DELETE' },
  ),
  library: (botId) => request(`/api/mybots/${encodeURIComponent(botId)}/library`),
  libraryItem: (botId, itemId) => request(
    `/api/mybots/${encodeURIComponent(botId)}/library/${encodeURIComponent(itemId)}`,
  ),
  libraryFile: (botId, itemId) => binaryRequest(
    `/api/mybots/${encodeURIComponent(botId)}/library/${encodeURIComponent(itemId)}/file`,
  ),
  upload: (botId, file, options) => uploadRequest(
    `/api/mybots/${encodeURIComponent(botId)}/upload`,
    file,
    options,
  ),
  fileBlob: (botId, fileId) => binaryRequest(
    `/api/mybots/${encodeURIComponent(botId)}/uploads/${encodeURIComponent(fileId)}`,
  ),
  send: (botId, text, attachments, { signal, clientRequestId } = {}) => {
    const body = { text: text || '' };
    if (Array.isArray(attachments) && attachments.length) body.attachments = attachments;
    if (clientRequestId) body.client_request_id = clientRequestId;
    return request(`/api/mybots/${encodeURIComponent(botId)}/messages`, {
      method: 'POST',
      body,
      signal,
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

function abortedReadError(signal) {
  if (signal?.reason?.recoverableNetwork) return signal.reason;
  if (signal?.reason) return signal.reason;
  return Object.assign(new Error('The operation was aborted.'), { name: 'AbortError' });
}

function readChunk(reader, signal) {
  if (!signal) return reader.read();
  if (signal.aborted) return Promise.reject(abortedReadError(signal));
  return new Promise((resolve, reject) => {
    const fail = () => {
      reader.cancel().catch(() => {});
      reject(abortedReadError(signal));
    };
    if (signal.aborted) {
      fail();
      return;
    }
    const onAbort = () => fail();
    signal.addEventListener('abort', onAbort, { once: true });
    reader.read().then(
      (chunk) => {
        signal.removeEventListener('abort', onAbort);
        resolve(chunk);
      },
      (err) => {
        signal.removeEventListener('abort', onAbort);
        reject(err);
      },
    );
  });
}

async function readSseResponse(response, onEvent, onChunk, signal) {
  if (!response.body || typeof response.body.getReader !== 'function') {
    throw new Error(translate('api.streamUnsupported'));
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  while (true) {
    const { value, done } = await readChunk(reader, signal);
    if (done) break;
    onChunk?.();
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
  const error = new Error(typeof detail === 'string' && detail ? detail : translate('api.requestFailed', { status: response.status }));
  error.status = response.status;
  return error;
}

export async function streamRun(botId, runId, { signal, onEvent, onActivity, idleMs = 0, after = 0 } = {}) {
  // 空闲计时只能 abort 自己的控制器。调用方的 signal 没有 abort 方法。
  const local = new AbortController();
  const followParent = () => {
    if (!local.signal.aborted) local.abort(signal?.reason);
  };
  if (signal?.aborted) followParent();
  else signal?.addEventListener('abort', followParent, { once: true });
  let timer = null;
  const bump = () => {
    onActivity?.();
    if (!idleMs || local.signal.aborted) return;
    if (timer) clearTimeout(timer);
    timer = setTimeout(() => {
      if (!local.signal.aborted) local.abort(networkStallError());
    }, idleMs);
  };
  try {
    bump();
    const headers = { Accept: 'text/event-stream' };
    const token = getToken();
    if (token) headers.Authorization = `Bearer ${token}`;
    if (after) headers['Last-Event-ID'] = String(after);
    const response = await fetch(
      `/api/mybots/${encodeURIComponent(botId)}/runs/${encodeURIComponent(runId)}/stream?after=${encodeURIComponent(after || 0)}`,
      { headers, signal: local.signal },
    );
    if (local.signal.aborted) {
      if (local.signal.reason?.recoverableNetwork) throw local.signal.reason;
      return;
    }
    if (!response.ok) throw sseError(response, await response.text());
    bump();
    await readSseResponse(response, onEvent, bump, local.signal);
  } catch (err) {
    if (local.signal.reason?.recoverableNetwork) throw local.signal.reason;
    if (signal?.reason?.recoverableNetwork) throw signal.reason;
    if (isStreamAbort(err, local.signal) || isStreamAbort(err, signal)) return;
    throw err;
  } finally {
    if (timer) clearTimeout(timer);
    signal?.removeEventListener('abort', followParent);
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
