export const ADMIN_SECTIONS = [
  { id: 'account', zh: '账号', en: 'Accounts' },
  { id: 'models', zh: '模型', en: 'Models' },
  { id: 'runtime', zh: '运行时', en: 'Runtime' },
  { id: 'copy', zh: '文案', en: 'Copy' },
  { id: 'ops', zh: '自动化', en: 'Automation' },
  { id: 'micro', zh: '微投研', en: 'Micro research' },
  { id: 'bots', zh: 'Bot 与技能', en: 'Bots and skills' },
  { id: 'data', zh: '数据', en: 'Data' },
];

export const CHAT_GATE_KEYS = [
  'max_concurrent_jobs',
  'main_wall_timeout_sec',
  'finalization_timeout_sec',
  'tool_timeout_sec',
  'max_rounds',
  'llm_error_400_max_attempts',
  'tool_failure_streak_limit',
  'orchestration_input_budget_tokens',
  'orchestration_output_budget_tokens',
  'orchestration_planner_input_reserve_tokens',
  'orchestration_planner_output_reserve_tokens',
  'orchestration_final_input_reserve_tokens',
  'orchestration_final_output_reserve_tokens',
  'orchestration_planner_timeout_sec',
  'orchestration_child_timeout_soft_sec',
  'orchestration_child_timeout_hard_sec',
  'orchestration_child_max_rounds',
  'orchestration_required_coverage_threshold',
  'orchestration_guide_accountability_threshold',
  'orchestration_request_coverage_threshold',
  'humanizer_enabled',
  'humanizer_timeout_sec',
  'humanizer_max_output_tokens',
];

export const MICRO_LIMIT_KEYS = [
  'max_calls',
  'max_repairs',
  'max_seconds',
  'max_total_tokens',
  'max_output_tokens',
  'max_context_chars',
  'max_reply_tokens',
  'max_tool_calls',
];

const AUTOMATION_WRAPPER_KEYS = [
  'available_tool_groups',
  'orchestrator_limits',
  'source',
  'sources',
  'updated_by',
  'updated_at',
  'storage_available',
  'overridden_fields',
  'effect',
];

export function adminText(language, zh, en) {
  return language === 'en' ? en : zh;
}

export function showAdminEntry(profile) {
  return profile?.role === 'admin';
}

export function adminSection(id) {
  if (!id) return 'account';
  return ADMIN_SECTIONS.some((item) => item.id === id) ? id : '';
}

function objectValue(value) {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

export function parseJsonObject(text, label) {
  let value;
  try {
    value = JSON.parse(text);
  } catch {
    throw new Error(`${label}_json`);
  }
  if (!objectValue(value)) throw new Error(`${label}_object`);
  return value;
}

export function chatGatePutBody(value) {
  const source = objectValue(value?.config) && ('storage_available' in value || 'sources' in value || 'overridden_fields' in value)
    ? value.config
    : value;
  if (!objectValue(source)) throw new Error('chat_gate_missing');
  const body = {};
  for (const key of CHAT_GATE_KEYS) {
    if (source[key] !== undefined && source[key] !== null) body[key] = source[key];
  }
  if (!Object.keys(body).length) throw new Error('chat_gate_missing');
  return body;
}

export function automationPutBody(value) {
  const wrapped = objectValue(value?.config) && (
    'storage_available' in value || 'available_tool_groups' in value || 'orchestrator_limits' in value
  );
  const source = wrapped ? value.config : value;
  if (!objectValue(source)) throw new Error('automation_config_missing');
  const body = { ...source };
  for (const key of AUTOMATION_WRAPPER_KEYS) delete body[key];
  return body;
}

export function splitAutomationConfig(config) {
  const source = objectValue(config) ? config : {};
  const { validation_contract: validation, notify, ...engine } = source;
  return {
    engine,
    validation_contract: objectValue(validation) ? validation : {},
    notify: objectValue(notify) ? notify : {},
  };
}

export function fundPolicyPutBody(value) {
  const policy = objectValue(value?.policy) && ('meta' in value || 'source' in value)
    ? value.policy
    : value;
  if (!objectValue(policy)) throw new Error('fund_policy_missing');
  return policy;
}

export function microResearchPutBody(value) {
  const source = objectValue(value?.config) && ('bounds' in value || 'defaults' in value || 'effect' in value)
    ? value.config
    : value;
  if (!objectValue(source)) throw new Error('micro_config_missing');
  const body = {};
  for (const key of MICRO_LIMIT_KEYS) {
    const number = Number(source[key]);
    if (!Number.isInteger(number)) throw new Error(`${key}_integer`);
    body[key] = number;
  }
  return body;
}

export function modelWriteBody(form = {}, { catalog = 'harness', creating = false } = {}) {
  const blankNumber = (name) => {
    const raw = form[name];
    if (raw === '' || raw === null || raw === undefined) return null;
    return Number(raw);
  };
  const body = {
    key: String(form.key || '').trim(),
    name: String(form.name || '').trim(),
    backend: String(form.backend || '').trim(),
    provider: String(form.provider || '').trim() || (catalog === 'mybot' ? 'deepseek' : 'custom'),
    base_url: String(form.base_url || '').trim(),
    timeout_sec: Number(form.timeout_sec || 60),
    enabled: Boolean(form.enabled),
    thinking_level: String(form.thinking_level || 'high'),
    step_reflect: form.step_reflect !== false,
    max_tokens: blankNumber('max_tokens'),
    temperature: blankNumber('temperature'),
    top_p: blankNumber('top_p'),
    seed: blankNumber('seed'),
    price_per_1k_input: Number(form.price_per_1k_input ?? 0.57),
    price_per_1k_output: Number(form.price_per_1k_output ?? 2.3),
    extra_config: String(form.extra_config || '{}').trim() || '{}',
    sort_order: Number(form.sort_order || 0),
  };
  JSON.parse(body.extra_config);
  const secret = String(form.api_key || '');
  if (creating) body.api_key = secret;
  else if (secret && !secret.includes('•')) body.api_key = secret;
  if (catalog !== 'mybot') body.is_default = Boolean(form.is_default);
  return body;
}
