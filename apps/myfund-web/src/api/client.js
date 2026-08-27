// myfund API client
// - 基础地址：VITE_API_BASE（默认 /api，dev 下由 vite proxy 转发到后端）
// - 鉴权：JWT 存 localStorage（key: myfund_token），请求自动带 Authorization: Bearer

const TOKEN_KEY = 'myfund_token';

export function getToken() {
  return localStorage.getItem(TOKEN_KEY);
}

export function setToken(token) {
  if (token) {
    localStorage.setItem(TOKEN_KEY, token);
  } else {
    localStorage.removeItem(TOKEN_KEY);
  }
}

export function clearToken() {
  localStorage.removeItem(TOKEN_KEY);
}

const API_BASE = import.meta.env.VITE_API_BASE || '/api';

export class ApiError extends Error {
  constructor(message, status, data) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.data = data;
  }
}

/**
 * 统一 fetch 封装
 * @param {string} path 相对路径，如 '/quote/batch'（会自动拼接 API_BASE）
 * @param {object} options { method, body, headers, auth }
 */
export async function apiFetch(path, options = {}) {
  const { method = 'GET', body, headers = {}, auth = true } = options;

  const finalHeaders = { ...headers };
  if (body !== undefined && !(body instanceof FormData)) {
    finalHeaders['Content-Type'] = 'application/json';
  }
  if (auth) {
    const token = getToken();
    if (token) {
      finalHeaders['Authorization'] = `Bearer ${token}`;
    }
  }

  let res;
  try {
    res = await fetch(`${API_BASE}${path}`, {
      method,
      headers: finalHeaders,
      body: body instanceof FormData ? body : body !== undefined ? JSON.stringify(body) : undefined,
    });
  } catch (err) {
    throw new ApiError(`网络请求失败：${err.message}`, 0, null);
  }

  if (!res.ok) {
    let data = null;
    try {
      data = await res.json();
    } catch {
      // 非 JSON 响应体
    }
    const message = (data && (data.message || data.error || data.detail)) || `请求失败（HTTP ${res.status}）`;
    throw new ApiError(message, res.status, data);
  }

  const text = await res.text();
  if (!text) return null;
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

// 便捷方法
export const api = {
  get: (path, options) => apiFetch(path, { ...options, method: 'GET' }),
  post: (path, body, options) => apiFetch(path, { ...options, method: 'POST', body }),
  put: (path, body, options) => apiFetch(path, { ...options, method: 'PUT', body }),
  patch: (path, body, options) => apiFetch(path, { ...options, method: 'PATCH', body }),
  del: (path, options) => apiFetch(path, { ...options, method: 'DELETE' }),
};

// 认证接口
export const authApi = {
  login: (payload) => api.post('/auth/login', payload),
  register: (payload) => api.post('/auth/register', payload),
  oauthGoogleUrl: () => `${API_BASE}/auth/oauth/google`,
  // 后端没有 /auth/logout 端点（JWT 无状态）：前端本地清理所有 myfund_* 即可
  logout: () => {
    Object.keys(localStorage)
      .filter((k) => k.startsWith('myfund_'))
      .forEach((k) => localStorage.removeItem(k));
  },
};

// 自选列表接口（与后端 watchlist.py 契约一致：type/symbol/name/market/group_id）
export const watchlistApi = {
  list: (type) => api.get(`/watchlist?type=${encodeURIComponent(type)}`),
  listByGroup: (groupId) =>
    groupId != null
      ? api.get(`/watchlist?group_id=${encodeURIComponent(groupId)}`)
      : api.get('/watchlist'),
  add: (payload) => api.post('/watchlist', payload),
  remove: (id) => api.del(`/watchlist/${id}`),
};

export const watchlistGroupApi = {
  list: () => api.get('/watchlist/groups'),
  create: (name) => api.post('/watchlist/groups', { name }),
  patch: (id, payload) => api.patch(`/watchlist/groups/${id}`, payload),
  remove: (id) => api.del(`/watchlist/groups/${id}`),
};

export const searchLocalApi = {
  search: (q, limit = 10) =>
    api.get(`/search/local?q=${encodeURIComponent(q)}&limit=${limit}`),
};

export const watchlistQuotesApi = {
  list: (groupId) =>
    groupId != null
      ? api.get(`/watchlist/quotes?group_id=${encodeURIComponent(groupId)}`)
      : api.get('/watchlist/quotes'),
};

// 行情 / 诊断接口
export const marketApi = {
  quoteBatch: (symbols) => {
    const list = Array.isArray(symbols) ? symbols.join(',') : String(symbols || '');
    return api.get(`/quote/batch?symbols=${encodeURIComponent(list)}`);
  },
  kline: (symbol, period = 5, limit = 80) =>
    api.get(
      `/kline?symbol=${encodeURIComponent(symbol)}&period=${encodeURIComponent(period)}&limit=${limit}`,
    ),
  search: (q, limit = 10) =>
    api.get(`/search?q=${encodeURIComponent(q)}&limit=${limit}`),
};

/** 把自选代码转成 kline/search 用的 sh/sz/hk 前缀形式 */
export function toMarketSymbol(code) {
  const s = String(code || '').trim();
  if (/^(sh|sz|bj|hk|us)/i.test(s)) return s.toLowerCase();
  const digits = s.replace(/\D/g, '');
  if (digits.length === 6) {
    if (/^[569]/.test(digits)) return `sh${digits}`;
    return `sz${digits}`;
  }
  if (digits.length === 5) return `hk${digits}`;
  if (/^[A-Z]{1,5}$/i.test(s)) return `us${s.toUpperCase()}`;
  return s;
}

export const MODEL_STORAGE_KEY = 'myfund_model';
export const MODEL_OPTIONS = [
  { id: 'flash', label: 'myfund flash' },
  { id: 'pro', label: 'myfund Pro' },
  { id: 'auto', label: '自动' },
];

export function readStoredModel() {
  try {
    const raw = localStorage.getItem(MODEL_STORAGE_KEY);
    if (raw === 'pro' || raw === 'flash' || raw === 'auto') return raw;
  } catch {
    // 忽略
  }
  return 'flash';
}

export function persistModel(id) {
  const next = id === 'pro' || id === 'flash' || id === 'auto' ? id : 'flash';
  try {
    localStorage.setItem(MODEL_STORAGE_KEY, next);
  } catch {
    // 忽略
  }
  return next;
}

export const SESSIONS_CHANGED = 'myfund-sessions-changed';

export function notifySessionsChanged() {
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent(SESSIONS_CHANGED));
  }
}

export const chatApi = {
  send: (payload) => api.post('/chat', payload),
  upload: (file) => {
    const body = new FormData();
    body.append('file', file);
    return api.post('/chat/upload', body);
  },
  fileUrl: (id) => `${API_BASE}/chat/uploads/${encodeURIComponent(id)}`,
  fileBlob: async (id) => {
    const token = getToken();
    const res = await fetch(`${API_BASE}/chat/uploads/${encodeURIComponent(id)}`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) throw new ApiError(`附件读取失败（HTTP ${res.status}）`, res.status, null);
    return res.blob();
  },
  // 轮询诊断任务状态：{ job_id, session_id, status, answer, events, clarification?, proposal_id? }
  status: (jobId) => api.get(`/chat/jobs/${encodeURIComponent(jobId)}`),
  session: (sessionId) => api.get(`/chat/sessions/${encodeURIComponent(sessionId)}`),
  listSessions: () => api.get('/chat/sessions'),
  patchSession: (sessionId, payload) =>
    api.patch(`/chat/sessions/${encodeURIComponent(sessionId)}`, payload),
  deleteSession: (sessionId) => api.del(`/chat/sessions/${encodeURIComponent(sessionId)}`),
};

// 自动化任务 CRUD + 立即运行 / 生成 prompt / 执行记录
export const automationsApi = {
  list: () => api.get('/automations'),
  get: (id) => api.get(`/automations/${id}`),
  create: (payload) => api.post('/automations', payload),
  update: (id, payload) => api.patch(`/automations/${id}`, payload),
  remove: (id) => api.del(`/automations/${id}`),
  approve: (id) => api.post(`/automations/${id}/approve`, {}),
  reject: (id, reason) => api.post(`/automations/${id}/reject`, reason ? { reason } : {}),
  rebuild: (id) => api.post(`/automations/${id}/rebuild`, {}),
  run: (id) => api.post(`/automations/${id}/run`, {}),
  generate: (payload) => api.post('/automations/generate', payload),
  listRuns: ({ task_id, limit, offset } = {}) => {
    const q = new URLSearchParams();
    if (task_id != null && task_id !== '') q.set('task_id', String(task_id));
    if (limit != null) q.set('limit', String(limit));
    if (offset != null) q.set('offset', String(offset));
    const qs = q.toString();
    return api.get(`/automations/runs${qs ? `?${qs}` : ''}`);
  },
  deleteRun: (id) => api.del(`/automations/runs/${id}`),
  lookupRun: ({ run_id, output_name } = {}) => {
    const q = new URLSearchParams();
    if (run_id != null && run_id !== '') q.set('run_id', String(run_id));
    if (output_name != null && output_name !== '') q.set('output_name', String(output_name));
    const qs = q.toString();
    return api.get(`/automations/runs/lookup${qs ? `?${qs}` : ''}`);
  },
  confirmRun: (id, { answer, rerun } = {}) =>
    api.post(`/automations/runs/${id}/confirm`, { answer, rerun: Boolean(rerun) }),
  decideProposal: (id, { action } = {}) =>
    api.post(`/automations/runs/${id}/proposal`, { action }),
  supplementTask: (taskId, { content, rerun } = {}) =>
    api.post(`/automations/tasks/${taskId}/supplement`, {
      content,
      rerun: Boolean(rerun),
    }),
  packageTree: (id) => api.get(`/automations/${id}/package/tree`),
  packageFile: (id, path) =>
    api.get(`/automations/${id}/package/file?path=${encodeURIComponent(path)}`),
};

// 产物文档（按用户隔离的 artifacts 目录）
export const artifactsApi = {
  tree: () => api.get('/artifacts/tree'),
  read: (path) => api.get(`/artifacts/read?path=${encodeURIComponent(path)}`),
  fileUrl: (path) => {
    const token = getToken();
    const q = `path=${encodeURIComponent(path)}`;
    const t = token ? `&token=${encodeURIComponent(token)}` : '';
    return `${API_BASE}/artifacts/file?${q}${t}`;
  },
};

// 消息通道（密钥由后端脱敏；前端不 mock）
export const channelsApi = {
  list: () => api.get('/channels'),
  create: (payload) => api.post('/channels', payload),
  update: (id, payload) => api.patch(`/channels/${encodeURIComponent(id)}`, payload),
  test: (id) => api.post(`/channels/${encodeURIComponent(id)}/test`, {}),
  bindStart: (id) => api.post(`/channels/${encodeURIComponent(id)}/bind-start`, {}),
  bindStatus: (id) => api.get(`/channels/${encodeURIComponent(id)}/bind-status`),
  unbind: (id, bindingId) =>
    api.post(`/channels/${encodeURIComponent(id)}/unbind`, { binding_id: bindingId }),
};
