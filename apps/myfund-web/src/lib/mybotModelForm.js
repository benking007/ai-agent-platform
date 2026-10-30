const outputForEffort = (level) => String(level || '').trim().toLowerCase() === 'max' ? 131072 : 65536;

export function emptyMybotModel() {
  return {
    id: null, key: '', name: '', backend: '', provider: 'deepseek',
    base_url: 'https://api.deepseek.com/v1', api_key: '', timeout_sec: 60,
    enabled: true, thinking_level: 'high', max_tokens: 65536,
    temperature: null, top_p: null, seed: null, extra_config: '{}',
  };
}

function optionalNumber(raw) {
  return raw == null || String(raw).trim() === '' ? null : Number(raw);
}

export function withMybotEffort(form, effort) {
  const next = { ...form, thinking_level: effort };
  const cap = optionalNumber(form.max_tokens);
  if (cap == null || cap === outputForEffort(form.thinking_level)) {
    next.max_tokens = outputForEffort(effort);
  }
  return next;
}

function isDeepseekModel(form) {
  return String(form.provider || '').trim().toLowerCase() === 'deepseek'
    && String(form.backend || form.key || '').trim().toLowerCase().startsWith('deepseek');
}

export function mybotMaxOutputTokens(form) {
  return isDeepseekModel(form) ? 393216 : 1000000;
}

export function mybotSamplingPolicy(form) {
  const deepseek = isDeepseekModel(form);
  let extra;
  try { extra = JSON.parse(form.extra_config || '{}'); } catch { extra = {}; }
  const thinking = extra?.thinking;
  const enabled = thinking && typeof thinking === 'object'
    ? String(thinking.type || '').toLowerCase() === 'enabled'
    : String(extra?.reasoning_effort || 'high').toLowerCase() !== 'none';
  return { samplingDisabled: deepseek && enabled, seedDisabled: deepseek };
}

export function mybotModelPayload(form) {
  const payload = {
    key: form.key.trim(), name: form.name.trim(), backend: form.backend.trim(),
    provider: form.provider.trim() || 'deepseek', base_url: form.base_url.trim(),
    timeout_sec: Number(form.timeout_sec) || 60, enabled: Boolean(form.enabled),
    thinking_level: form.thinking_level || 'high',
    max_tokens: optionalNumber(form.max_tokens), temperature: optionalNumber(form.temperature),
    top_p: optionalNumber(form.top_p), seed: optionalNumber(form.seed),
    extra_config: String(form.extra_config || '{}'),
  };
  if (String(form.api_key || '').trim()) payload.api_key = form.api_key.trim();
  return payload;
}
