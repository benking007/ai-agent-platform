import { request } from '../api.js';

const BASE = '/api/user/llm';
export const PROVIDER_KINDS = ['openai_compatible', 'deepseek', 'glm'];
export const PROVIDER_PRESETS = {
  openai_compatible: 'https://api.openai.com/v1',
  deepseek: 'https://api.deepseek.com',
  glm: 'https://open.bigmodel.cn/api/paas/v4',
};

async function boundedCall(action, { signal, timeoutMs = 15000 } = {}) {
  const controller = new AbortController();
  const abort = () => controller.abort(signal?.reason);
  if (signal?.aborted) abort();
  else signal?.addEventListener('abort', abort, { once: true });
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try { return await action(controller.signal); }
  finally { clearTimeout(timer); signal?.removeEventListener('abort', abort); }
}

const call = (path, { method, body, ...options } = {}) =>
  boundedCall((signal) => request(`${BASE}${path}`, { method, body, signal }), options);

export const llmSettingsApi = {
  get: (options) => call('', options).then(normalizeLlmSettings),
  createProvider: (body, options) => call('/providers', { method: 'POST', body, ...options }),
  updateProvider: (id, body, options) => call(`/providers/${encodeURIComponent(id)}`, { method: 'PATCH', body, ...options }),
  deleteProvider: (id, options) => call(`/providers/${encodeURIComponent(id)}`, { method: 'DELETE', ...options }),
  probeProvider: (id, options) => call(`/providers/${encodeURIComponent(id)}/probe`, { method: 'POST', timeoutMs: 30000, ...options }),
  createModel: (providerId, body, options) => call(`/providers/${encodeURIComponent(providerId)}/models`, { method: 'POST', body, ...options }),
  updateModel: (id, body, options) => call(`/models/${encodeURIComponent(id)}`, { method: 'PATCH', body, ...options }),
  deleteModel: (id, options) => call(`/models/${encodeURIComponent(id)}`, { method: 'DELETE', ...options }),
  testModel: (id, options) => call(`/models/${encodeURIComponent(id)}/test`, { method: 'POST', timeoutMs: 130000, ...options }),
  setDefault: (modelId, options) => call('/default', { method: 'PUT', body: { model_id: modelId ?? null }, ...options }),
  setBotModel: (botId, modelId, options) => call(`/bots/${encodeURIComponent(botId)}`, { method: 'PUT', body: { model_id: modelId ?? null }, ...options }),
};

export function normalizeLlmSettings(data) {
  const providers = Array.isArray(data?.providers) ? data.providers.map((provider) => ({
    ...provider,
    models: Array.isArray(provider.models) ? provider.models : [],
  })) : [];
  const bots = {};
  for (const item of Array.isArray(data?.bots) ? data.bots : []) {
    if (item && item.bot_id != null && item.model_id != null) bots[item.bot_id] = item.model_id;
  }
  return { providers, defaultModelId: data?.default_model_id ?? null, bots };
}

/** Enabled models flattened for pickers, labelled with their provider. */
export function selectableModels(providers) {
  return (providers || []).flatMap((provider) => provider.models
    .filter((model) => model.enabled)
    .map((model) => ({ id: model.id, label: `${model.label} · ${provider.name}` })));
}

export function validateProviderForm(form, { requireKey = true } = {}) {
  const name = String(form?.name || '').trim();
  const baseUrl = String(form?.base_url || '').trim();
  const apiKey = String(form?.api_key || '').trim();
  if (!name || name.length > 64) return 'providerNameInvalid';
  if (!PROVIDER_KINDS.includes(form?.kind)) return 'providerKindInvalid';
  let url;
  try { url = new URL(baseUrl); } catch { return 'baseUrlInvalid'; }
  if (url.protocol !== 'https:' || url.username || url.password || url.search || url.hash) return 'baseUrlInvalid';
  if ((requireKey || apiKey) && (apiKey.length < 8 || apiKey.length > 512 || /\s/.test(apiKey))) return 'apiKeyInvalid';
  return '';
}

export function validateModelForm(form) {
  const label = String(form?.label || '').trim();
  const modelName = String(form?.model_name || '').trim();
  if (!label || label.length > 64) return 'modelLabelInvalid';
  if (!modelName || modelName.length > 128 || /\s/.test(modelName)) return 'modelNameInvalid';
  return '';
}

export function providerPayload(form, { includeEmptyKey = false } = {}) {
  const body = { name: form.name.trim(), kind: form.kind, base_url: form.base_url.trim() };
  const apiKey = String(form.api_key || '').trim();
  if (apiKey || includeEmptyKey) body.api_key = apiKey;
  return body;
}
