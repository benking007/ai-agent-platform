const JSON_FIELDS = {
  tool_whitelist: 'array',
  tool_groups_override: 'object',
  token_quota: 'object',
  fallback_policy: 'object',
  params_schema: 'object',
};

const GENERIC_DESCRIPTION_RE = /^(?:处理|负责|解决|分析|研究)?(?:所有|各类|相关)?(?:金融|投资|股票|基金)?(?:问题|任务|需求|事务)$/u;
const GENERIC_DESCRIPTIONS = new Set(['处理金融问题', '处理金融任务', '金融助手', '金融分析助手', '执行金融分析']);

export function emptySubagentForm() {
  return {
    id: null,
    version: null,
    name: '',
    display_name: '',
    description: '',
    enabled: true,
    agent_type: 'executor',
    model_alias: '',
    constraint_file: '',
    prompt_override: '',
    tool_whitelist: '[]',
    tool_groups_override: '',
    readonly: true,
    max_react_steps: 8,
    timeout_seconds: 120,
    token_quota: '',
    audit_level: 'strict',
    fallback_policy: '',
    params_schema: '',
  };
}

function prettyJson(value, empty = '') {
  if (value == null) return empty;
  return JSON.stringify(value, null, 2);
}

export function subagentToForm(item = {}) {
  return {
    ...emptySubagentForm(),
    ...item,
    id: item.id ?? null,
    version: item.version ?? null,
    name: String(item.name ?? ''),
    display_name: String(item.display_name ?? ''),
    description: String(item.description ?? ''),
    enabled: item.enabled !== false && item.enabled !== 0,
    readonly: item.readonly !== false && item.readonly !== 0,
    model_alias: String(item.model_alias ?? ''),
    constraint_file: String(item.constraint_file ?? ''),
    prompt_override: String(item.prompt_override ?? ''),
    tool_whitelist: prettyJson(Array.isArray(item.tool_whitelist) ? item.tool_whitelist : [], '[]'),
    tool_groups_override: prettyJson(item.tool_groups_override),
    token_quota: prettyJson(item.token_quota),
    fallback_policy: prettyJson(item.fallback_policy),
    params_schema: prettyJson(item.params_schema),
    max_react_steps: Number(item.max_react_steps) || 8,
    timeout_seconds: Number(item.timeout_seconds) || 120,
  };
}

function parseJsonField(value, field, expected) {
  const raw = String(value ?? '').trim();
  if (!raw) return field === 'tool_whitelist' ? [] : null;
  let parsed;
  try {
    parsed = JSON.parse(raw);
  } catch {
    throw new Error('invalid_json');
  }
  if (expected === 'array') {
    if (!Array.isArray(parsed) || parsed.some((item) => typeof item !== 'string')) {
      throw new Error('string_array_required');
    }
  } else if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    throw new Error('object_required');
  }
  return parsed;
}

export function isBroadSubagentDescription(value) {
  const compact = String(value || '').replace(/[\s，。；、,.!?！？]/gu, '');
  return GENERIC_DESCRIPTIONS.has(compact) || GENERIC_DESCRIPTION_RE.test(compact);
}

export function validateSubagentForm(form = {}) {
  const errors = {};
  const name = String(form.name || '').trim();
  const displayName = String(form.display_name || '').trim();
  const description = String(form.description || '').trim();
  if (!/^[a-z][a-z0-9_]{1,63}$/.test(name)) errors.name = 'name';
  if (!displayName || displayName.length > 128) errors.display_name = 'display_name';
  if (isBroadSubagentDescription(description)) errors.description = 'description_broad';
  else if (description.length < 12 || description.length > 512) errors.description = 'description_length';
  if (String(form.constraint_file || '').trim()
      && !/^AGENTS\.[A-Za-z0-9_-]+\.md$/.test(String(form.constraint_file).trim())) {
    errors.constraint_file = 'constraint_file';
  }
  const maxSteps = Number(form.max_react_steps);
  if (!Number.isInteger(maxSteps) || maxSteps < 1 || maxSteps > 100) errors.max_react_steps = 'integer_range';
  const timeout = Number(form.timeout_seconds);
  if (!Number.isInteger(timeout) || timeout < 1 || timeout > 3600) errors.timeout_seconds = 'integer_range';
  for (const [field, expected] of Object.entries(JSON_FIELDS)) {
    try {
      parseJsonField(form[field], field, expected);
    } catch (error) {
      errors[field] = error.message;
    }
  }
  return errors;
}

export function buildSubagentPayload(form = {}) {
  const errors = validateSubagentForm(form);
  if (Object.keys(errors).length) return { errors, payload: null };
  const payload = {
    name: String(form.name).trim(),
    display_name: String(form.display_name).trim(),
    description: String(form.description).trim().replace(/\s+/g, ' '),
    enabled: Boolean(form.enabled),
    agent_type: 'executor',
    model_alias: String(form.model_alias || '').trim() || null,
    constraint_file: String(form.constraint_file || '').trim() || null,
    prompt_override: String(form.prompt_override || '').trim() || null,
    readonly: Boolean(form.readonly),
    max_react_steps: Number(form.max_react_steps),
    timeout_seconds: Number(form.timeout_seconds),
    audit_level: ['strict', 'trace', 'summary'].includes(form.audit_level) ? form.audit_level : 'strict',
  };
  for (const [field, expected] of Object.entries(JSON_FIELDS)) {
    payload[field] = parseJsonField(form[field], field, expected);
  }
  return { errors: {}, payload };
}

export function subagentItemsFromResponse(payload) {
  const items = Array.isArray(payload) ? payload : payload?.items;
  if (!Array.isArray(items)) throw new Error('invalid_subagent_response');
  return items.map((item) => ({
    ...item,
    enabled: item.enabled !== false && item.enabled !== 0,
    readonly: item.readonly !== false && item.readonly !== 0,
    resolved_tools: Array.isArray(item.resolved_tools) ? item.resolved_tools : [],
    run_stats: item.run_stats && typeof item.run_stats === 'object'
      ? item.run_stats
      : { trace_count: 0, last_trace_id: null },
  }));
}

const TRACE_EVENT_TYPES = new Set(['run_started', 'agent_event', 'tool_call', 'run_terminal']);

export function traceEventsFromResponse(payload) {
  const events = Array.isArray(payload?.events) ? payload.events : [];
  return events
    .filter((event) => event && TRACE_EVENT_TYPES.has(event.event_type))
    .map((event, index) => ({
      ...event,
      key: `${event.seq ?? index}-${event.event_type}`,
      title: event.event_type === 'tool_call'
        ? String(event.tool || 'tool')
        : event.event_type === 'agent_event'
          ? String(event.kind || 'agent_event')
          : event.event_type,
      input_ref: typeof event.input_ref === 'string' ? event.input_ref : '',
      output_ref: typeof event.output_ref === 'string' ? event.output_ref : '',
    }));
}

export function formatTraceFileContent(value) {
  if (typeof value === 'string') return value;
  return JSON.stringify(value, null, 2);
}
