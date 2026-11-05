// myfund API client
// - 基础地址：VITE_API_BASE（默认 /api，dev 下由 vite proxy 转发到后端）
// - Web 鉴权：localStorage JWT；桌面鉴权：仅保存非机密标记，JWT 在主进程加密存储。

const TOKEN_KEY = 'myfund_token';
const USER_STORAGE_KEY = 'myfund_user';
const PUBLIC_AVATAR_URL = '/api/user/avatar';
export const DEFAULT_API_TIMEOUT_MS = 30_000;
// 旧版把服务器绝对路径写入 avatar_url，<img src> 无法加载。
const FILESYSTEM_AVATAR_RE = /^(?:[A-Za-z]:[\\/]|\\\\|\/(?:root|home|var|tmp|opt|usr|mnt|srv|data)\/)/;

export const DEFAULT_USER_PREFERENCES = {
  theme: 'light',
  language: 'zh',
  agent_persona: '',
};

export function getToken() {
  return localStorage.getItem(TOKEN_KEY);
}

export function setToken(token) {
  if (typeof window !== 'undefined' && window.myfundDesktop && token && token !== 'desktop-session') {
    throw new Error('Desktop credentials must remain in the main process');
  }
  if (token) {
    localStorage.setItem(TOKEN_KEY, token);
  } else {
    localStorage.removeItem(TOKEN_KEY);
  }
}

export function clearToken() {
  localStorage.removeItem(TOKEN_KEY);
  if (typeof window !== 'undefined') window.myfundDesktop?.logout().catch(() => {});
}

let _sessionExpiredHandled = false;

/** 单测用：重置 401 只处理一次的守卫。 */
export function resetSessionExpiredGuardForTests() {
  _sessionExpiredHandled = false;
}

/**
 * 鉴权接口 401：清掉本地登录态并跳转登录页（只触发一次，避免轮询风暴）。
 * @returns {boolean} 是否是本次调用实际执行了清理
 */
export function handleAuthExpired(options = {}) {
  if (_sessionExpiredHandled) return false;
  _sessionExpiredHandled = true;
  if (typeof window !== 'undefined') window.myfundDesktop?.logout().catch(() => {});
  const storage = options.storage
    || (typeof localStorage !== 'undefined' ? localStorage : null);
  if (storage) {
    const keys = [];
    for (let i = 0; i < storage.length; i += 1) {
      const key = storage.key(i);
      if (key && key.startsWith('myfund_')) keys.push(key);
    }
    keys.forEach((key) => storage.removeItem(key));
  }
  const loginUrl = '/login?expired=1';
  const assign = options.assign || ((url) => {
    if (typeof window === 'undefined' || !window.location) return;
    const path = window.location.pathname || '';
    if (path === '/login') return;
    window.location.assign(url);
  });
  assign(loginUrl);
  return true;
}

/** 判断 avatar_url 是否可作为 <img src>；本地绝对路径一律视为不可用。 */
export function isAccessibleAvatarUrl(url) {
  if (url == null) return false;
  const value = String(url).trim();
  if (!value) return false;
  if (FILESYSTEM_AVATAR_RE.test(value) || value.includes('/data/uploads/')) return false;
  if (value.startsWith('http://') || value.startsWith('https://')) return true;
  return value.startsWith('/') && !value.startsWith('//');
}

/**
 * 相对路径头像拼短时签名与防缓存参数。
 * 长期 JWT 不进入 URL；绝对路径返回空串，由 UI 回退文字头像。
 */
export function resolveAvatarImageSrc(avatarUrl, options = {}) {
  if (!isAccessibleAvatarUrl(avatarUrl)) return '';
  const params = new URLSearchParams();
  const fileQs = options.fileQs || options.avatar_file_qs;
  const isLocalPath = String(avatarUrl).startsWith('/') && !String(avatarUrl).startsWith('//');
  if (fileQs && isLocalPath) {
    const signed = new URLSearchParams(String(fileQs));
    signed.forEach((value, key) => params.set(key, value));
  }
  if (options.version != null && String(options.version) !== '') {
    params.set('v', String(options.version));
  }
  const query = params.toString();
  if (!query) return avatarUrl;
  return `${avatarUrl}${String(avatarUrl).includes('?') ? '&' : '?'}${query}`;
}

const API_BASE = import.meta.env?.VITE_API_BASE || '/api';

export class ApiError extends Error {
  constructor(message, status, data) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.data = data;
  }
}

let _maintenanceHandler = () => {};

/** 注册 503 维护回调；传入非函数则回落到 no-op。 */
export function setMaintenanceHandler(fn) {
  _maintenanceHandler = typeof fn === 'function' ? fn : () => {};
}

/** 单测用：恢复默认 no-op。 */
export function resetMaintenanceHandlerForTests() {
  _maintenanceHandler = () => {};
}

/** 503 且 body.detail 含「维护」时视为全局维护开关。 */
export function isMaintenanceDetail(data) {
  const detail = data == null ? null : data.detail;
  if (typeof detail === 'string') return detail.includes('维护');
  if (Array.isArray(detail)) {
    return detail.some((item) => {
      if (typeof item === 'string') return item.includes('维护');
      const text = item?.msg ?? item?.message ?? '';
      return String(text).includes('维护');
    });
  }
  return false;
}

function notifyMaintenance() {
  try {
    _maintenanceHandler();
  } catch {
    // handler 默认 no-op；业务回调异常不阻断请求路径
  }
}

function createRequestAbortState(externalSignal, timeoutMs) {
  const controller = new AbortController();
  const parsedTimeout = Number(timeoutMs);
  const effectiveTimeout = Number.isFinite(parsedTimeout) && parsedTimeout > 0
    ? parsedTimeout
    : DEFAULT_API_TIMEOUT_MS;
  let timedOut = false;

  const abortFromCaller = () => controller.abort(externalSignal?.reason);
  if (externalSignal?.aborted) {
    abortFromCaller();
  } else if (externalSignal) {
    externalSignal.addEventListener('abort', abortFromCaller, { once: true });
  }
  const timer = setTimeout(() => {
    timedOut = true;
    controller.abort(new DOMException('Request timed out', 'TimeoutError'));
  }, effectiveTimeout);

  return {
    signal: controller.signal,
    didTimeout: () => timedOut,
    wasCallerAborted: () => Boolean(externalSignal?.aborted),
    cleanup: () => {
      clearTimeout(timer);
      externalSignal?.removeEventListener('abort', abortFromCaller);
    },
  };
}

function requestTransportError(error, abortState) {
  if (error instanceof ApiError) return error;
  if (abortState.didTimeout()) {
    return new ApiError('请求超时，请稍后重试', 0, { code: 'request_timeout' });
  }
  if (abortState.wasCallerAborted()) {
    return new ApiError('请求已取消', 0, { code: 'request_aborted' });
  }
  return new ApiError(`网络请求失败：${error?.message || '未知错误'}`, 0, null);
}

/**
 * 统一 fetch 封装
 * @param {string} path 相对路径，如 '/quote/batch'（会自动拼接 API_BASE）
 * @param {object} options { method, body, headers, auth, signal, timeoutMs }
 */
export async function apiFetch(path, options = {}) {
  if (import.meta.env?.DEV && typeof window !== 'undefined' && window.myfundLocalQA) {
    throw new ApiError('开发界面样本未连接业务接口', 0, { code: 'local_qa' });
  }
  const {
    method = 'GET',
    body,
    headers = {},
    auth = true,
    signal: callerSignal,
    timeoutMs = DEFAULT_API_TIMEOUT_MS,
  } = options;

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

  const abortState = createRequestAbortState(callerSignal, timeoutMs);
  try {
    const res = await fetch(`${API_BASE}${path}`, {
      method,
      headers: finalHeaders,
      body: body instanceof FormData ? body : body !== undefined ? JSON.stringify(body) : undefined,
      signal: abortState.signal,
    });

    if (!res.ok) {
      let data = null;
      try {
        data = await res.json();
      } catch {
        // 非 JSON 响应体
      }
      const rawDetail = data && (data.message || data.error || data.detail);
      const message = Array.isArray(rawDetail)
        ? (rawDetail[0]?.msg || rawDetail[0]?.message || rawDetail[0] || `请求失败（HTTP ${res.status}）`)
        : (typeof rawDetail === 'string' && rawDetail ? rawDetail : `请求失败（HTTP ${res.status}）`);
      if (res.status === 503 && isMaintenanceDetail(data)) {
        notifyMaintenance();
        // 仍抛 ApiError，供已有 try/catch 消化；App 已切到维护页，页面不会崩。
        throw new ApiError(message, res.status, data);
      }
      if (res.status === 401 && auth) {
        handleAuthExpired();
      }
      throw new ApiError(message, res.status, data);
    }

    const text = await res.text();
    if (!text) return null;
    try {
      return JSON.parse(text);
    } catch {
      return text;
    }
  } catch (err) {
    throw requestTransportError(err, abortState);
  } finally {
    abortState.cleanup();
  }
}

async function fetchArtifactBlob(path, options = {}) {
  const {
    signal: callerSignal,
    timeoutMs = DEFAULT_API_TIMEOUT_MS,
  } = options;
  const abortState = createRequestAbortState(callerSignal, timeoutMs);
  const headers = {};
  const token = getToken();
  if (token) headers.Authorization = `Bearer ${token}`;

  try {
    const response = await fetch(
      `${API_BASE}/artifacts/file?path=${encodeURIComponent(path)}`,
      { headers, signal: abortState.signal },
    );
    if (!response.ok) {
      if (response.status === 401) handleAuthExpired();
      throw new ApiError(`请求失败（HTTP ${response.status}）`, response.status, null);
    }
    return await response.blob();
  } catch (error) {
    throw requestTransportError(error, abortState);
  } finally {
    abortState.cleanup();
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

// 认证接口（登录/注册/验证码均为公开接口，不带 JWT）
export const authApi = {
  captcha: () => api.get('/auth/captcha', { auth: false }),
  login: (payload) => api.post('/auth/login', payload, { auth: false }),
  register: (payload) => api.post('/auth/register', payload, { auth: false }),
  registerVerify: (payload) => api.post('/auth/register/verify', payload, { auth: false }),
  loginCode: (payload) => api.post('/auth/login/code', payload, { auth: false }),
  loginCodeVerify: (payload) => api.post('/auth/login/code/verify', payload, { auth: false }),
  forgot: (payload) => api.post('/auth/forgot', payload, { auth: false }),
  reset: (payload) => api.post('/auth/reset', payload, { auth: false }),
  googleBind: (payload) => api.post('/auth/oauth/google/bind', payload, { auth: false }),
  googleExchange: (payload) => api.post('/auth/oauth/google/exchange', payload, { auth: false }),
  // Web 端整页跳转到后端 OAuth 入口；桌面端走 window.myfundDesktop.loginGoogle 系统浏览器流程。
  oauthGoogleUrl: () => `${API_BASE}/auth/oauth/google`,
  // 后端没有 /auth/logout 端点（JWT 无状态）：前端本地清理所有 myfund_* 即可
  logout: () => {
    clearToken();
    Object.keys(localStorage)
      .filter((k) => k.startsWith('myfund_'))
      .forEach((k) => localStorage.removeItem(k));
  },
};

function normalizeInteger(value) {
  const number = Number(value);
  return Number.isFinite(number) ? Math.trunc(number) : undefined;
}

/** 统一解析 /user/me，兼容直接返回用户对象或 { user } 包装。 */
export function normalizeUserResponse(payload) {
  const data = payload?.data && typeof payload.data === 'object' ? payload.data : null;
  const nestedUser = payload?.user ?? data?.user;
  const candidate = nestedUser ?? data ?? payload;
  if (!candidate || typeof candidate !== 'object' || Array.isArray(candidate)) return {};
  const normalized = { ...candidate };
  const rawRole = candidate.role ?? payload?.role ?? data?.role;
  const role = rawRole === 'admin' || rawRole === 'user'
    ? rawRole
    : undefined;
  const rawBalance = candidate.balance ?? data?.balance ?? payload?.balance;
  const balance = normalizeInteger(rawBalance);
  if (balance !== undefined) normalized.balance = balance;
  normalized.preferences = {
    ...DEFAULT_USER_PREFERENCES,
    ...(candidate.preferences && typeof candidate.preferences === 'object' ? candidate.preferences : {}),
  };
  if (normalized.preferences.theme !== 'dark') normalized.preferences.theme = 'light';
  if (normalized.preferences.language !== 'en') normalized.preferences.language = 'zh';
  if (typeof normalized.preferences.agent_persona !== 'string') normalized.preferences.agent_persona = '';
  normalized.avatar_type = candidate.avatar_type === 'image' ? 'image' : 'text';
  normalized.avatar_text = candidate.avatar_text ?? '';
  normalized.avatar_color = candidate.avatar_color || '#111111';
  const rawAvatarUrl = candidate.avatar_url ?? null;
  normalized.avatar_url = isAccessibleAvatarUrl(rawAvatarUrl) ? rawAvatarUrl : null;
  normalized.display_name = candidate.display_name ?? candidate.name ?? candidate.username ?? '';
  normalized.google_sub = candidate.google_sub ?? null;
  return role ? { ...normalized, role } : normalized;
}

export function readCachedUser() {
  try {
    const raw = localStorage.getItem(USER_STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    return normalizeUserResponse(parsed);
  } catch {
    return {};
  }
}

export const USER_CHANGED = 'myfund-user-changed';

export function notifyUserChanged() {
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent(USER_CHANGED));
  }
}

export function cacheUser(user) {
  const current = readCachedUser();
  const next = { ...current, ...normalizeUserResponse(user) };
  const balance = normalizeInteger(next.balance);
  if (balance !== undefined) next.balance = balance;
  try {
    localStorage.setItem(USER_STORAGE_KEY, JSON.stringify(next));
  } catch {
    // 忽略本地存储错误
  }
  notifyUserChanged();
  return next;
}

/** 登录/注册验证成功后写入 token + myfund_user，兼容 email/username。无 token 返回 null。 */
export function persistAuthSession(data, fallbackName = '') {
  const token = data?.token || data?.access_token || data?.jwt;
  if (!token) return null;
  setToken(token);
  const username = typeof data?.username === 'string' ? data.username.trim() : '';
  const email = typeof data?.email === 'string' ? data.email.trim() : '';
  const name = username || email || String(fallbackName || '').trim();
  cacheUser({
    id: data?.id,
    email,
    username,
    name,
    display_name: name,
    balance: data?.balance,
  });
  return token;
}

async function uploadUserAvatar(file) {
  const body = new FormData();
  body.append('file', file);
  const result = await api.post('/user/avatar', body);
  const rawUrl = result?.avatar_url ?? result?.url ?? PUBLIC_AVATAR_URL;
  const avatarUrl = isAccessibleAvatarUrl(rawUrl) ? rawUrl : PUBLIC_AVATAR_URL;
  const avatarUpdatedAt = Date.now();
  cacheUser({
    avatar_type: 'image',
    avatar_url: avatarUrl,
    avatar_updated_at: avatarUpdatedAt,
  });
  return { ...result, avatar_type: 'image', avatar_url: avatarUrl, avatar_updated_at: avatarUpdatedAt };
}

export const userApi = {
  me: () => api.get('/user/me').then((payload) => cacheUser(payload)),
  profile: () => api.get('/user/me').then((payload) => cacheUser(payload)),
  patch: (payload) => api.patch('/user/me', payload).then((response) => cacheUser(response)),
  patchPreferences: (preferences) => api.patch('/user/me', { preferences }).then((response) => cacheUser(response)),
  password: (payload) => api.put('/user/password', payload),
  changePassword: (payload) => api.put('/user/password', payload),
  avatar: (file) => uploadUserAvatar(file),
  uploadAvatar: (file) => uploadUserAvatar(file),
  points: () => api.get('/user/points'),
  pointsSummary: () => api.get('/user/points'),
  transactions: (filters = {}) => {
    const params = new URLSearchParams();
    ['type', 'date_from', 'date_to', 'min_points', 'max_points', 'page', 'page_size'].forEach((key) => {
      if (filters[key] !== undefined && filters[key] !== null && String(filters[key]) !== '') {
        params.set(key, String(filters[key]));
      }
    });
    const query = params.toString();
    return api.get(`/user/points/transactions${query ? `?${query}` : ''}`);
  },
};

// 自选列表接口（与后端 watchlist.py 契约一致：type/symbol/name/market/group_id）
export const watchlistApi = {
  list: (type) => api.get(`/watchlist?type=${encodeURIComponent(type)}`),
  listByGroup: (groupId, type) => {
    const params = [];
    if (groupId != null) params.push(`group_id=${encodeURIComponent(groupId)}`);
    if (type) params.push(`type=${encodeURIComponent(type)}`);
    return api.get(`/watchlist${params.length ? `?${params.join('&')}` : ''}`);
  },
  add: (payload) => api.post('/watchlist', payload),
  remove: (id) => api.del(`/watchlist/${id}`),
};

export const positionsApi = {
  list: () => api.get('/holdings'),
  quotes: (opts) => {
    const params = new URLSearchParams();
    if (opts && opts.includeFunds === false) params.set('include_funds', '0');
    if (opts && opts.includeFunds === true) params.set('include_funds', '1');
    if (opts && opts.generateEstimates === false) params.set('generate_estimates', '0');
    if (opts && opts.onlyFunds === true) params.set('only_funds', '1');
    const qs = params.toString();
    return api.get(qs ? `/holdings/quotes?${qs}` : '/holdings/quotes');
  },
  fx: () => api.get('/holdings/fx'),
  goldBanks: () => api.get('/holdings/gold-banks'),
  goldPrice: (sub) => api.get(`/holdings/gold-price?sub=${encodeURIComponent(sub || '')}`),
  ocr: (file) => {
    const body = new FormData();
    body.append('file', file);
    return api.post('/holdings/ocr', body, { timeoutMs: 90_000 });
  },
  add: (payload) => api.post('/holdings', payload),
  update: (id, payload) => api.put(`/holdings/${id}`, payload),
  remove: (id) => api.del(`/holdings/${id}`),
};

export const watchlistGroupApi = {
  list: () => api.get('/watchlist/groups'),
  create: (name) => api.post('/watchlist/groups', { name }),
  patch: (id, payload) => api.patch(`/watchlist/groups/${id}`, payload),
  remove: (id) => api.del(`/watchlist/groups/${id}`),
};

/** 解析 /templates 列表；card_config 原样透传（引导卡渲染依赖该字段）。 */
export function parseTemplatesList(data) {
  const items = Array.isArray(data) ? data : data?.items ?? data?.templates;
  if (!Array.isArray(items)) return [];
  return items.map((item) => {
    if (!item || typeof item !== 'object') return item;
    const raw = item.card_config;
    const card_config = raw && typeof raw === 'object' && !Array.isArray(raw) ? raw : null;
    return { ...item, card_config };
  });
}

// 策略模板管理接口（模板写操作由后端校验 admin 权限）
export const templatesApi = {
  list: (category) => {
    const query = category ? `?category=${encodeURIComponent(category)}` : '';
    return api.get(`/templates${query}`);
  },
  create: (payload) => api.post('/templates', payload),
  update: (id, payload) => api.put(`/templates/${encodeURIComponent(id)}`, payload),
  remove: (id) => api.del(`/templates/${encodeURIComponent(id)}`),
};

// 模型管理接口；列表对已登录用户开放，写操作由后端校验 admin 权限。
export const modelsApi = {
  list: () => api.get('/models'),
  create: (payload) => api.post('/models', payload),
  update: (id, payload) => api.put(`/models/${encodeURIComponent(id)}`, payload),
  remove: (id) => api.del(`/models/${encodeURIComponent(id)}`),
};

export const mybotModelsApi = {
  list: () => api.get('/admin/mybot-models'),
  create: (payload) => api.post('/admin/mybot-models', payload),
  update: (id, payload) => api.put(`/admin/mybot-models/${encodeURIComponent(id)}`, payload),
  remove: (id) => api.del(`/admin/mybot-models/${encodeURIComponent(id)}`),
  select: (key) => api.put('/admin/mybot-models/selection', { key }),
};

function automationStatsQuery({ type, date = 'today' } = {}) {
  const params = new URLSearchParams({ date: date || 'today' });
  if (type) params.set('type', type);
  return params.toString();
}

function automationRunsQuery(opts = {}) {
  const normalized = typeof opts === 'number' ? { limit: opts } : (opts || {});
  const { limit = 50, date = 'today', type } = normalized;
  const params = new URLSearchParams({
    limit: String(limit),
    date: date || 'today',
  });
  if (type) params.set('type', type);
  return params.toString();
}

// 自动化全局配置与运营统计；所有端点由后端统一校验 admin 权限。
export const mybotMemoAdminApi = {
  get: () => api.get('/admin/mybot-memo-config'),
  save: (payload) => api.put('/admin/mybot-memo-config', payload),
  removeBot: (botId) => api.del(`/admin/mybot-memo-config/${encodeURIComponent(botId)}`),
};

export const automationAdminApi = {
  getConfig: () => api.get('/admin/automation-config'),
  saveConfig: (payload) => api.put('/admin/automation-config', payload),
  stats: (opts = {}) => api.get(`/admin/automation-stats?${automationStatsQuery(opts)}`),
  failedRuns: (opts = {}) => api.get(`/admin/automation-runs/failed?${automationRunsQuery(opts)}`),
  successRuns: (opts = {}) => api.get(`/admin/automation-runs/success?${automationRunsQuery(opts)}`),
  runLog: (runId) => api.get(`/admin/automation-runs/${encodeURIComponent(runId)}/log`),
  runDetail: (runId) => api.get(`/admin/automation-runs/${encodeURIComponent(runId)}/detail`),
  runFile: (runId, path) => api.get(
    `/admin/automation-runs/${encodeURIComponent(runId)}/file?path=${encodeURIComponent(path)}`,
  ),
};

// 基金估值策略运营覆盖；GET/PUT 均由后端校验 admin 权限。
export const fundStrategyAdminApi = {
  get: () => api.get('/admin/fund-strategy-policy'),
  update: (payload) => api.put('/admin/fund-strategy-policy', payload),
};

// 普通 invest 对话门控；GET/PUT 均由后端校验 admin 权限。
export const chatGateAdminApi = {
  get: () => api.get('/admin/chat-gate-config'),
  update: (payload) => api.put('/admin/chat-gate-config', payload),
};

// 主代理、子代理与工具注入清单的 admin 聚合读接口；写入仍走原有两套 API。
export const harnessAdminApi = {
  get: () => api.get('/admin/harness-config'),
};

// 微投研面板开发预算；独立于普通对话与子代理，GET/PUT 均要求管理员权限。
export const microResearchAdminApi = {
  get: (options) => api.get('/admin/micro-research-config', options),
  update: (payload) => api.put('/admin/micro-research-config', payload),
  getQuality: (options) => api.get('/admin/micro-research-config/quality', options),
  updateQuality: (payload) => api.put('/admin/micro-research-config/quality', payload),
};

// Agent harness 约束文件管理接口；所有操作由后端校验 admin 权限。
export const agentsFilesApi = {
  list: () => api.get('/admin/agents-files'),
  get: (role) => api.get(`/admin/agents-files/${encodeURIComponent(role)}`),
  update: (role, content) => api.put(`/admin/agents-files/${encodeURIComponent(role)}`, { content }),
};

// 对话系统提示模板；列表与保存由后端校验 admin 权限。每次对话现场读库，不缓存正文。
export const agentPromptTemplatesApi = {
  list: () => api.get('/admin/agent-prompt-templates'),
  get: (key) => api.get(`/admin/agent-prompt-templates/${encodeURIComponent(key)}`),
  update: (key, payload) => api.put(
    `/admin/agent-prompt-templates/${encodeURIComponent(key)}`,
    payload,
  ),
};

// 专职子代理注册表、版本、试运行与 chat trace 审计；全部由后端校验 admin 权限。
export const subagentsAdminApi = {
  list: () => api.get('/admin/subagents?include_disabled=true&include_stats=true'),
  get: (id) => api.get(`/admin/subagents/${encodeURIComponent(id)}`),
  create: (payload) => api.post('/admin/subagents', payload),
  update: (id, payload) => api.patch(`/admin/subagents/${encodeURIComponent(id)}`, payload),
  setEnabled: (id, enabled, expectedVersion) => api.post(
    `/admin/subagents/${encodeURIComponent(id)}/enabled`,
    { enabled: Boolean(enabled), expected_version: expectedVersion },
  ),
  remove: (id, expectedVersion) => apiFetch(`/admin/subagents/${encodeURIComponent(id)}`, {
    method: 'DELETE',
    body: { expected_version: expectedVersion },
  }),
  versions: (id) => api.get(`/admin/subagents/${encodeURIComponent(id)}/versions`),
  rollback: (id, version, expectedVersion) => api.post(
    `/admin/subagents/${encodeURIComponent(id)}/versions/${encodeURIComponent(version)}/rollback`,
    { expected_version: expectedVersion },
  ),
  dryRun: (id, params = null) => api.post(
    `/admin/subagents/${encodeURIComponent(id)}/dry-run`,
    params ? { params } : {},
  ),
  trace: (traceRef) => api.get(`/admin/subagents/traces/${encodeURIComponent(traceRef)}`),
  traceFile: (traceRef, path) => api.get(
    `/admin/subagents/traces/${encodeURIComponent(traceRef)}/files/${String(path || '').split('/').map(encodeURIComponent).join('/')}`,
  ),
};

// 可消费因子目录只读接口；列表与详情均由后端校验 admin 权限。
export const factorsApi = {
  list: ({ source, type, enabled } = {}) => {
    const params = new URLSearchParams();
    if (source) params.set('source', String(source));
    if (type) params.set('type', String(type));
    if (enabled != null) params.set('enabled', String(Boolean(enabled)));
    const query = params.toString();
    return api.get(`/admin/factors${query ? `?${query}` : ''}`);
  },
  detail: (factorKey) => api.get(`/admin/factors/${encodeURIComponent(factorKey)}`),
};

// 分析框架指南管理接口；所有操作由后端校验 admin 权限。
export const guidesFilesApi = {
  list: () => api.get('/admin/guides-files'),
  get: (name) => api.get(`/admin/guides-files/${encodeURIComponent(name)}`),
  update: (name, content) => api.put(`/admin/guides-files/${encodeURIComponent(name)}`, { content }),
};

// 技能源码文件管理接口；列表 / 读取 / 更新由后端校验 admin 权限。不可新增或删除。
export const skillsFilesApi = {
  list: () => api.get('/admin/skills-files'),
  get: (skill, file) => api.get(
    `/admin/skills-files/${encodeURIComponent(skill)}/${encodeURIComponent(file)}`,
  ),
  update: (skill, file, content) => api.put(
    `/admin/skills-files/${encodeURIComponent(skill)}/${encodeURIComponent(file)}`,
    { content },
  ),
};

// 全局硬约束文件管理接口；所有操作由后端校验 admin 权限。
export const hardRulesApi = {
  get: () => api.get('/admin/hard-rules'),
  update: (content) => api.put('/admin/hard-rules', { content }),
};

// fin-data / iFund 数据索引管理接口；所有操作由后端校验 admin 权限。
export const indexFilesApi = {
  get: () => api.get('/admin/index-files'),
  update: (content) => api.put('/admin/index-files', { content }),
};

// 管理员用户与点数接口。
// list 契约：{ items, total }；兼容旧版裸数组或仅有 items。
// stats 契约：GET /api/admin/users/stats（与 list 同属 admin 命名空间）。
export const adminUsersApi = {
  list: ({ q, limit, offset } = {}) => {
    const params = new URLSearchParams();
    if (q != null && String(q).trim()) params.set('q', String(q).trim());
    if (limit != null) params.set('limit', String(limit));
    if (offset != null) params.set('offset', String(offset));
    const query = params.toString();
    return api.get(`/admin/users${query ? `?${query}` : ''}`);
  },
  stats: () => api.get('/admin/users/stats'),
  patch: (id, payload) => api.patch(`/admin/users/${encodeURIComponent(id)}`, payload),
  points: (id, payload) => api.post(`/admin/users/${encodeURIComponent(id)}/points`, payload),
};

// 条件选股 badcase 复盘；列表与标记复盘均由后端校验 admin 权限。
export const screenBadcasesApi = {
  list: ({ reviewed, fail_code, from, to, tool, limit, offset } = {}) => {
    const params = new URLSearchParams();
    if (reviewed === true || reviewed === false) params.set('reviewed', String(reviewed));
    else if (reviewed === 'true' || reviewed === 'false') params.set('reviewed', reviewed);
    if (fail_code) params.set('fail_code', String(fail_code));
    if (tool) params.set('tool', String(tool));
    if (from) params.set('from', String(from));
    if (to) params.set('to', String(to));
    if (limit != null) params.set('limit', String(limit));
    if (offset != null) params.set('offset', String(offset));
    const query = params.toString();
    return api.get(`/admin/screen-badcases${query ? `?${query}` : ''}`);
  },
  review: (id, reviewNote) => api.post(
    `/admin/screen-badcases/${encodeURIComponent(id)}/review`,
    { review_note: reviewNote },
  ),
};

export const routeAdminApi = {
  meta: () => api.get('/admin/route-dicts/meta'),
  listKeywords: (filters = {}) => {
    const params = new URLSearchParams();
    if (filters.group_name) params.set('group_name', String(filters.group_name));
    if (filters.enabled === true || filters.enabled === false) params.set('enabled', String(filters.enabled));
    const query = params.toString();
    return api.get(`/admin/route-keywords${query ? `?${query}` : ''}`);
  },
  createKeyword: (payload) => api.post('/admin/route-keywords', payload),
  updateKeyword: (id, payload) => api.patch(`/admin/route-keywords/${encodeURIComponent(id)}`, payload),
  enableKeyword: (id, enabled) => api.post(`/admin/route-keywords/${encodeURIComponent(id)}/enabled`, { enabled }),
  deleteKeyword: (id) => apiFetch(`/admin/route-keywords/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  listTriggers: (filters = {}) => {
    const params = new URLSearchParams();
    if (filters.group_name) params.set('group_name', String(filters.group_name));
    if (filters.enabled === true || filters.enabled === false) params.set('enabled', String(filters.enabled));
    const query = params.toString();
    return api.get(`/admin/route-triggers${query ? `?${query}` : ''}`);
  },
  createTrigger: (payload) => api.post('/admin/route-triggers', payload),
  updateTrigger: (id, payload) => api.patch(`/admin/route-triggers/${encodeURIComponent(id)}`, payload),
  enableTrigger: (id, enabled) => api.post(`/admin/route-triggers/${encodeURIComponent(id)}/enabled`, { enabled }),
  deleteTrigger: (id) => apiFetch(`/admin/route-triggers/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  listBanks: () => api.get('/admin/route-bank'),
  getBank: (version) => api.get(`/admin/route-bank/${encodeURIComponent(version)}`),
  saveBank: (version, bank) => api.put(`/admin/route-bank/${encodeURIComponent(version)}`, { bank }),
  proposeBank: (payload) => api.post('/admin/route-bank/propose', payload),
  publishBank: (version) => api.post(`/admin/route-bank/${encodeURIComponent(version)}/publish`),
  listExamples: (filters = {}) => {
    const params = new URLSearchParams();
    if (filters.status) params.set('status', String(filters.status));
    if (filters.gold_route) params.set('gold_route', String(filters.gold_route));
    if (filters.limit != null) params.set('limit', String(filters.limit));
    if (filters.offset != null) params.set('offset', String(filters.offset));
    const query = params.toString();
    return api.get(`/admin/route-examples${query ? `?${query}` : ''}`);
  },
  acceptExample: (id) => api.post(`/admin/route-examples/${encodeURIComponent(id)}/accept`),
  rejectExample: (id) => api.post(`/admin/route-examples/${encodeURIComponent(id)}/reject`),
};

export const searchLocalApi = {
  search: (q, limit = 10, type) => {
    const params = new URLSearchParams();
    params.set('q', q);
    params.set('limit', String(limit));
    if (type) params.set('type', String(type));
    return api.get(`/search/local?${params.toString()}`);
  },
};

const MOCK_FUND_DISCLAIMER =
  '净值估算仅供参考，实际涨跌幅以基金公司公布为准，不构成投资建议';

/** 后端 /watchlist/funds 未就绪时的联调样例（仅 404/501/网络失败时回退） */
const MOCK_FUND_WATCHLIST = {
  updated_at: '2026-08-29T15:00:00+08:00',
  stale: true,
  items: [
    {
      id: 'mock-000001',
      code: '000001',
      name: '华夏成长',
      nav: 1.2345,
      nav_date: '2026-08-28',
      change: 0.0123,
      change_pct: 1.01,
      ret_3m: 4.56,
      ret_6m: 8.12,
      ret_12m: 15.3,
      est: {
        est_change_pct: 0.32,
        est_time: '14:52',
        strategy: 'equity',
        alpha: 0.85,
        confidence: 0.65,
        bias: 0.42,
        extra_note: '',
        breakdown: { top10: 0.21, industry: 0.08, market_adj: 0.03, bond: 0, cash: 0, fx: 0 },
        disclaimer: MOCK_FUND_DISCLAIMER,
      },
    },
    {
      id: 'mock-110022',
      code: '110022',
      name: '易方达消费行业',
      nav: 3.8912,
      nav_date: '2026-08-28',
      change: -0.0241,
      change_pct: -0.62,
      ret_3m: -2.18,
      ret_6m: 6.44,
      ret_12m: 21.07,
      est: {
        est_change_pct: -0.18,
        est_time: '14:52',
        strategy: 'sector',
        alpha: 1,
        confidence: 0.75,
        breakdown: { top10: -0.12, industry: -0.09, market_adj: 0.03, bond: 0, cash: 0, fx: 0 },
        disclaimer: MOCK_FUND_DISCLAIMER,
      },
    },
    {
      id: 'mock-000216',
      code: '000216',
      name: '华安黄金易ETF联接A',
      nav: 2.156,
      nav_date: '2026-08-28',
      change: 0.018,
      change_pct: 0.84,
      ret_3m: 7.21,
      ret_6m: 18.55,
      ret_12m: 32.4,
      est: {
        est_change_pct: 0.41,
        est_time: '16:14',
        strategy: 'gold',
        confidence: 0.8,
        extra_note: '盘中估算，以基金公司晚间公布净值为准',
        breakdown: { top10: 0, industry: 0, market_adj: 0, bond: 0, cash: 0.01, fx: 0.02 },
        disclaimer: MOCK_FUND_DISCLAIMER,
      },
    },
    {
      id: 'mock-003003',
      code: '003003',
      name: '华夏现金增利货币A',
      nav: 1.0001,
      nav_date: '2026-08-29',
      change: 0.0001,
      change_pct: 0.01,
      ret_3m: 0.42,
      ret_6m: 0.85,
      ret_12m: 1.71,
      est: null,
    },
  ],
};

function shouldFallbackFundList(err) {
  return err?.status === 404 || err?.status === 501 || err?.status === 0;
}

/** 列表 / 单只估算 JSON 原样透传（bias / extra_note / alpha / confidence 等新字段无需再解析）。 */
export const watchlistFundsApi = {
  list: async (groupId) => {
    const path =
      groupId != null
        ? `/watchlist/funds?group_id=${encodeURIComponent(groupId)}`
        : '/watchlist/funds';
    try {
      return await api.get(path);
    } catch (err) {
      if (shouldFallbackFundList(err)) {
        return { ...MOCK_FUND_WATCHLIST, mock: true };
      }
      throw err;
    }
  },
  estimate: async (code) => {
    try {
      return await api.get(`/watchlist/funds/${encodeURIComponent(code)}/estimate`);
    } catch (err) {
      if (shouldFallbackFundList(err)) {
        const hit = MOCK_FUND_WATCHLIST.items.find((x) => x.code === String(code));
        return hit?.est
          ? { code: String(code), ...hit.est }
          : { code: String(code), error: 'unavailable' };
      }
      throw err;
    }
  },
};

export const watchlistQuotesApi = {
  list: (groupId, type) => {
    const params = [];
    if (groupId != null) params.push(`group_id=${encodeURIComponent(groupId)}`);
    if (type) params.push(`type=${encodeURIComponent(type)}`);
    return api.get(`/watchlist/quotes${params.length ? `?${params.join('&')}` : ''}`);
  },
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
  { id: 'flash', value: 'flash', label: 'myfund flash' },
  { id: 'pro', value: 'pro', label: 'myfund Pro' },
  { id: 'auto', value: 'auto', label: '自动', isAuto: true },
];

export function readStoredModel() {
  try {
    const raw = localStorage.getItem(MODEL_STORAGE_KEY);
    if (typeof raw === 'string' && raw.trim()) return raw.trim();
  } catch {
    // 忽略
  }
  return 'flash';
}

export function persistModel(id) {
  const next = String(id ?? '').trim() || 'flash';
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

/** Keep optional automation metadata out of ordinary chat requests. */
export function buildChatPayload(payload = {}) {
  const body = payload && typeof payload === 'object' && !Array.isArray(payload)
    ? { ...payload }
    : {};
  if (!body.auto_meta || typeof body.auto_meta !== 'object' || Array.isArray(body.auto_meta)) {
    delete body.auto_meta;
  }
  // Research depth belongs to the server-side Harness. Strip stale values from
  // old callers so the composer can no longer force a shallow/deep route.
  delete body.research_mode;
  return body;
}

export const chatApi = {
  send: (payload) => api.post('/chat', buildChatPayload(payload)),
  subagents: () => api.get('/chat/subagents'),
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
  // 轮询诊断任务状态：{ job_id, session_id, status, answer, events, ask_user?, clarification?, proposal_id? }
  status: (jobId) => api.get(`/chat/jobs/${encodeURIComponent(jobId)}`),
  resume: (jobId) => api.post(`/chat/jobs/${encodeURIComponent(jobId)}/resume`, {}),
  stop: (sessionId) => api.post(`/chat/sessions/${encodeURIComponent(sessionId)}/stop`, {}),
  session: (sessionId) => api.get(`/chat/sessions/${encodeURIComponent(sessionId)}`),
  listSessions: () => api.get('/chat/sessions'),
  patchSession: (sessionId, payload) =>
    api.patch(`/chat/sessions/${encodeURIComponent(sessionId)}`, payload),
  deleteSession: (sessionId) => api.del(`/chat/sessions/${encodeURIComponent(sessionId)}`),
};

// 自动化任务 CRUD + 立即运行 / 生成 prompt / 执行记录
export const automationsApi = {
  list: () => api.get('/automations'),
  listChannel: (options) => api.get('/automations/channel', options),
  channelDetail: (watchId, options) => api.get(`/automations/channel/${encodeURIComponent(watchId)}`, options),
  stats: (opts = {}) => api.get(`/automations/stats?${automationStatsQuery(opts)}`),
  failedRuns: (opts = {}) => api.get(`/automations/runs/failed?${automationRunsQuery(opts)}`),
  successRuns: (opts = {}) => api.get(`/automations/runs/success?${automationRunsQuery(opts)}`),
  runLog: (runId) => api.get(`/automations/runs/${encodeURIComponent(runId)}/log`),
  runDetail: (runId) => api.get(`/automations/runs/${encodeURIComponent(runId)}/detail`),
  runFile: (runId, path) => api.get(
    `/automations/runs/${encodeURIComponent(runId)}/file?path=${encodeURIComponent(path)}`,
  ),
  get: (id) => api.get(`/automations/${id}`),
  versions: (id) => api.get(`/automations/${id}/versions`),
  create: (payload) => api.post('/automations', payload),
  update: (id, payload) => api.patch(`/automations/${id}`, payload),
  rollback: (id, version, expectedCurrentVersion) => api.post(
    `/automations/${id}/rollback`,
    {
      version,
      expected_current_version: expectedCurrentVersion,
    },
  ),
  feedback: (id, limit = 20) => api.get(
    `/automations/${encodeURIComponent(id)}/feedback?limit=${encodeURIComponent(limit)}`,
  ),
  submitFeedback: (runId, payload) => api.post(
    `/automations/runs/${encodeURIComponent(runId)}/feedback`,
    payload,
  ),
  confirmInferredSymbols: (id) => api.post(`/automations/${id}/confirm-inferred-symbols`, {}),
  remove: (id) => api.del(`/automations/${id}`),
  approve: (id) => api.post(`/automations/${id}/approve`, {}),
  reject: (id, reason) => api.post(`/automations/${id}/reject`, reason ? { reason } : {}),
  rebuild: (id) => api.post(`/automations/${id}/rebuild`, {}),
  run: (id) => api.post(`/automations/${id}/run`, {}),
  cancel: (id) => api.post(`/automations/${id}/cancel`, {}),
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
  fixScript: (taskId) => api.post(`/automations/tasks/${taskId}/fix-script`, {}),
  packageTree: (id) => api.get(`/automations/${id}/package/tree`),
  packageFile: (id, path) =>
    api.get(`/automations/${id}/package/file?path=${encodeURIComponent(path)}`),
  scriptLibrary: () => api.get('/automations/script-library'),
  signals: (id) => api.get(`/automations/${encodeURIComponent(id)}/signals`),
  testWatch: (id) => api.post(`/automations/${encodeURIComponent(id)}/watch/test`, {}),
};

// 产物文档（按用户隔离的 artifacts 目录）
export const artifactsApi = {
  tree: () => api.get('/artifacts/tree'),
  read: (path) => api.get(`/artifacts/read?path=${encodeURIComponent(path)}`),
  fetchBlob: (path, options) => fetchArtifactBlob(path, options),
};

// 个人知识图谱（后端按 JWT 用户隔离，不由前端传 user_id）
export const knowledgeApi = {
  graph: (filters = {}, options) => {
    const params = new URLSearchParams();
    params.set('limit', String(filters.limit ?? 300));
    if (filters.entityType) params.set('entity_type', String(filters.entityType));
    if (filters.watchlisted) params.set('watchlisted', '1');
    if (filters.includeDocs) params.set('include_docs', '1');
    return api.get(`/knowledge/graph?${params.toString()}`, options);
  },
  stats: (options) => api.get('/knowledge/stats', options),
  entity: (id, options) => api.get(`/knowledge/entities/${encodeURIComponent(id)}`, options),
  docs: (filters = {}, options) => {
    const params = new URLSearchParams();
    if (filters.page != null) params.set('page', String(filters.page));
    if (filters.pageSize != null) params.set('page_size', String(filters.pageSize));
    if (filters.status) params.set('status', String(filters.status));
    const query = params.toString();
    return api.get(`/knowledge/docs${query ? `?${query}` : ''}`, options);
  },
  doc: (id, options) => api.get(`/knowledge/docs/${encodeURIComponent(id)}`, options),
  reindex: (options) => api.post('/knowledge/reindex', {}, options),
};

// 消息通道（密钥由后端脱敏；前端不 mock）
export const channelsApi = {
  list: () => api.get('/channels'),
  create: (payload) => api.post('/channels', payload),
  update: (id, payload) => api.patch(`/channels/${encodeURIComponent(id)}`, payload),
  test: (id) => api.post(`/channels/${encodeURIComponent(id)}/test`, {}),
  bindStart: (id) => api.post(`/channels/${encodeURIComponent(id)}/bind-start`, {}),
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

export const sharesApi = {
  create: (payload) => api.post('/shares', payload),
  list: (status) => api.get(status ? `/shares?status=${encodeURIComponent(status)}` : '/shares'),
  close: (token) => api.post(`/shares/${encodeURIComponent(token)}/close`, {}),
};
