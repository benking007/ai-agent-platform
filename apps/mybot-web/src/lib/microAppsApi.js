import { request } from '../api.js';

const BASE = '/api/mybot/micro-apps';
const TOKEN = /^[A-Za-z0-9_-]{1,256}$/;
const SHARE = /^\/micro-share\/[A-Za-z0-9_-]{1,256}$/;
const part = (value) => encodeURIComponent(String(value));

async function publicRequest(token, { method = 'GET', body, signal } = {}) {
  if (!TOKEN.test(String(token || ''))) throw Object.assign(new Error('Share unavailable'), { status: 404 });
  const response = await fetch(`/api/public/micro-apps/${token}${body ? '/data' : ''}`, {
    method, headers: { Accept: 'application/json', ...(body ? { 'Content-Type': 'application/json' } : {}) },
    credentials: 'omit', cache: 'no-store', referrerPolicy: 'no-referrer',
    body: body ? JSON.stringify(body) : undefined, signal,
  });
  if (!response.ok) throw Object.assign(new Error('The shared app could not be loaded.'), { status: response.status });
  return response.json();
}

export const microAppsApi = {
  list: (options) => request(BASE, options),
  create: (body) => request(BASE, { method: 'POST', body }),
  get: (id, options) => request(`${BASE}/${part(id)}`, options),
  generate: (id, body) => request(`${BASE}/${part(id)}/generate`, { method: 'POST', body }),
  run: (id, runId, options) => request(`${BASE}/${part(id)}/runs/${part(runId)}`, options),
  save: (id, runId) => request(`${BASE}/${part(id)}/save`, { method: 'POST', body: { run_id: runId } }),
  history: (id, { beforeVersion, limit, signal } = {}) => {
    const params = new URLSearchParams();
    if (beforeVersion != null) params.set('before_version', String(beforeVersion));
    if (limit != null) params.set('limit', String(limit));
    const query = params.size ? `?${params}` : '';
    return request(`${BASE}/${part(id)}/history${query}`, { signal });
  },
  runtime: (id, options) => request(`${BASE}/${part(id)}/runtime`, options),
  delete: (id) => request(`${BASE}/${part(id)}`, { method: 'DELETE' }),
  share: (id) => request(`${BASE}/${part(id)}/share`, { method: 'POST', body: {} }),
  revoke: (id) => request(`${BASE}/${part(id)}/share`, { method: 'DELETE' }),
  data: (id, body, options = {}) => request(`${BASE}/${part(id)}/data`, { ...options, method: 'POST', body }),
  publicRuntime: publicRequest,
  publicData: (token, body, options = {}) => publicRequest(token, { ...options, method: 'POST', body }),
};

export function microShareUrl(result, origin = globalThis.location?.origin) {
  if (!SHARE.test(result?.share_path || '')) return '';
  try {
    const base = new URL(origin);
    return ['https:', 'http:'].includes(base.protocol) && !base.username && !base.password ? `${base.origin}${result.share_path}` : '';
  } catch { return ''; }
}

export function microIsGenerating(run) { return ['queued', 'running'].includes(run?.status); }
export function microPassed(run) { return run?.status === 'passed'; }
export function microHasVersion(app) { return Number(app?.latest_version || 0) > 0; }
export function microRunIsContinue(run) {
  const progress = run?.progress;
  const head = Array.isArray(progress) ? progress[0] : null;
  return head?.mode === 'continue';
}
export function microGenerationBody(text, { continueEdit = false } = {}) {
  const value = String(text ?? '').trim();
  if (!value) return null;
  return continueEdit ? { instruction: value } : { prompt: value };
}
