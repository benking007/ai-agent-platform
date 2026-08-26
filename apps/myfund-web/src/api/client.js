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

// 自选列表接口（与后端 watchlist.py 契约一致：type/symbol/name/market）
export const watchlistApi = {
  list: (type) => api.get(`/watchlist?type=${encodeURIComponent(type)}`),
  add: (payload) => api.post('/watchlist', payload),
  remove: (id) => api.del(`/watchlist/${id}`),
};

// 行情 / 诊断接口
export const marketApi = {
  quoteBatch: (symbols) => {
    const list = Array.isArray(symbols) ? symbols.join(',') : String(symbols || '');
    return api.get(`/quote/batch?symbols=${encodeURIComponent(list)}`);
  },
};

export const chatApi = {
  send: (payload) => api.post('/chat', payload),
  // 轮询诊断任务状态：返回 { job_id, status, log_path, log_tail, raw_output }
  status: (jobId) => api.get(`/chat/jobs/${encodeURIComponent(jobId)}`),
};
