import { getToken, request } from '../../api.js';

function withQuery(path, params = {}) {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === '') continue;
    search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `${path}?${text}` : path;
}

function skillFilePath(skill, file) {
  const parts = String(file || '').split('/').filter(Boolean).map((part) => encodeURIComponent(part));
  return `/api/admin/skills-files/${encodeURIComponent(skill)}/${parts.join('/')}`;
}

export const adminApi = {
  users: (params) => request(withQuery('/api/admin/users', params)),
  userStats: () => request('/api/admin/users/stats'),
  patchUser: (id, body) => request(`/api/admin/users/${encodeURIComponent(id)}`, { method: 'PATCH', body }),
  points: (id, body) => request(`/api/admin/users/${encodeURIComponent(id)}/points`, { method: 'POST', body }),
  maintenance: () => request('/api/admin/maintenance'),
  setMaintenance: (enabled) => request('/api/admin/maintenance', { method: 'POST', body: { enabled } }),
  mybotModels: () => request('/api/admin/mybot-models'),
  saveMybotModel: (body, id) => request(id ? `/api/admin/mybot-models/${encodeURIComponent(id)}` : '/api/admin/mybot-models', { method: id ? 'PUT' : 'POST', body }),
  deleteMybotModel: (id) => request(`/api/admin/mybot-models/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  selectMybotModel: (key) => request('/api/admin/mybot-models/selection', { method: 'PUT', body: { key } }),
  harnessModels: () => request('/api/models'),
  saveHarnessModel: (body, id) => request(id ? `/api/models/${encodeURIComponent(id)}` : '/api/models', { method: id ? 'PUT' : 'POST', body }),
  deleteHarnessModel: (id) => request(`/api/models/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  chatGate: () => request('/api/admin/chat-gate-config'),
  saveChatGate: (body) => request('/api/admin/chat-gate-config', { method: 'PUT', body }),
  automation: () => request('/api/admin/automation-config'),
  saveAutomation: (body) => request('/api/admin/automation-config', { method: 'PUT', body }),
  subagents: () => request('/api/admin/subagents'),
  createSubagent: (body) => request('/api/admin/subagents', { method: 'POST', body }),
  patchSubagent: (id, body) => request(`/api/admin/subagents/${encodeURIComponent(id)}`, { method: 'PATCH', body }),
  enableSubagent: (id, body) => request(`/api/admin/subagents/${encodeURIComponent(id)}/enabled`, { method: 'POST', body }),
  deleteSubagent: (id, body) => request(`/api/admin/subagents/${encodeURIComponent(id)}`, { method: 'DELETE', body }),
  agents: () => request('/api/admin/agents-files'),
  saveAgent: (role, content) => request(`/api/admin/agents-files/${encodeURIComponent(role)}`, { method: 'PUT', body: { content } }),
  templates: () => request('/api/admin/agent-prompt-templates'),
  saveTemplate: (key, body) => request(`/api/admin/agent-prompt-templates/${encodeURIComponent(key)}`, { method: 'PUT', body }),
  hardRules: () => request('/api/admin/hard-rules'),
  saveHardRules: (content) => request('/api/admin/hard-rules', { method: 'PUT', body: { content } }),
  indexFile: () => request('/api/admin/index-files'),
  saveIndexFile: (content) => request('/api/admin/index-files', { method: 'PUT', body: { content } }),
  guides: () => request('/api/admin/guides-files'),
  guide: (name) => request(`/api/admin/guides-files/${encodeURIComponent(name)}`),
  saveGuide: (name, content) => request(`/api/admin/guides-files/${encodeURIComponent(name)}`, { method: 'PUT', body: { content } }),
  automationStats: (params) => request(withQuery('/api/admin/automation-stats', params)),
  failedRuns: (params) => request(withQuery('/api/admin/automation-runs/failed', params)),
  successRuns: (params) => request(withQuery('/api/admin/automation-runs/success', params)),
  runLog: (id) => request(`/api/admin/automation-runs/${encodeURIComponent(id)}/log`),
  runDetail: (id) => request(`/api/admin/automation-runs/${encodeURIComponent(id)}/detail`),
  runFile: (id, path) => request(withQuery(`/api/admin/automation-runs/${encodeURIComponent(id)}/file`, { path })),
  micro: () => request('/api/admin/micro-research-config'),
  saveMicro: (body) => request('/api/admin/micro-research-config', { method: 'PUT', body }),
  microQuality: () => request('/api/admin/micro-research-config/quality'),
  saveMicroQuality: (visionMode) => request('/api/admin/micro-research-config/quality', { method: 'PUT', body: { vision_mode: visionMode } }),
  microHealth: (hours) => request(withQuery('/api/admin/micro-research/health', { hours })),
  microProbe: () => request('/api/admin/micro-research/browser-probe', { method: 'POST' }),
  memo: () => request('/api/admin/mybot-memo-config'),
  saveMemo: (body) => request('/api/admin/mybot-memo-config', { method: 'PUT', body }),
  deleteMemo: (botId) => request(`/api/admin/mybot-memo-config/${encodeURIComponent(botId)}`, { method: 'DELETE' }),
  skills: () => request('/api/admin/skills-files'),
  skillFile: (skill, file) => request(skillFilePath(skill, file)),
  saveSkillFile: (skill, file, content) => request(skillFilePath(skill, file), { method: 'PUT', body: { content } }),
  registry: () => request('/api/admin/skill-registry'),
  createRegistry: (body) => request('/api/admin/skill-registry', { method: 'POST', body }),
  disableRegistry: (id) => request(`/api/admin/skill-registry/${encodeURIComponent(id)}/disable`, { method: 'POST' }),
  deleteRegistry: (id) => request(`/api/admin/skill-registry/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  tickets: () => request('/api/admin/skill-registry/tickets/manual'),
  bundled: () => request('/api/admin/skill-registry/bundled/catalog'),
  importBundled: (name) => request('/api/admin/skill-registry/bundled/import', { method: 'POST', body: { name } }),
  reviewRegistry: (id, body) => request(`/api/admin/skill-registry/${encodeURIComponent(id)}/review`, { method: 'POST', body }),
  activateRegistry: (id, body) => request(`/api/admin/skill-registry/${encodeURIComponent(id)}/activate`, { method: 'POST', body }),
  assignRegistry: (id, body) => request(`/api/admin/skill-registry/${encodeURIComponent(id)}/assignment`, { method: 'PUT', body }),
  fundPolicy: () => request('/api/admin/fund-strategy-policy'),
  saveFundPolicy: (body) => request('/api/admin/fund-strategy-policy', { method: 'PUT', body }),
  factors: (params) => request(withQuery('/api/admin/factors', params)),
  badcases: (params) => request(withQuery('/api/admin/screen-badcases', params)),
  reviewBadcase: (id, body) => request(`/api/admin/screen-badcases/${encodeURIComponent(id)}/review`, { method: 'POST', body }),
  verifyBadcase: (id, body) => request(`/api/admin/screen-badcases/${encodeURIComponent(id)}/verify`, { method: 'POST', body }),
};

export async function uploadSharedSkill(file) {
  const headers = { Accept: 'application/json' };
  const token = getToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  headers['Idempotency-Key'] = globalThis.crypto?.randomUUID?.() || `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  const body = new FormData();
  body.append('file', file);
  const response = await fetch('/api/admin/skill-registry/upload', { method: 'POST', headers, body });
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
    throw new Error(typeof detail === 'string' ? detail : '上传失败');
  }
  return data;
}
