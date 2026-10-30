import { buildAutomationCreatePayload, EDITOR_MODE_WORKFLOW, EDITOR_MODE_PROMPT, symbolsToInput } from './automationCreatePayload.js';
import { fromSchedule } from './automationUtils.js';
import { normalizeNotifyChannel } from './channelUtils.js';
import { deserializeGraph } from './workflowGraph.js';
export const AUTOMATION_PATCH_FIELDS = [
  'name',
  'description',
  'task_type',
  'schedule_type',
  'schedule_value',
  'plan_type',
  'symbols',
  'enabled',
  'timezone',
  'prompt',
  'notify_channel',
  'params',
];

export function isWorkflowAutomation(task) {
  if (!task || typeof task !== 'object') return false;
  const type = String(task.task_type || '').trim().toLowerCase();
  const source = String(task.source || task.definition?.source || '').trim().toLowerCase();
  return type === 'workflow' || Boolean(task.params?.workflow || task.definition?.params?.workflow) || (!type && source === 'workflow');
}

export function workflowGraphFromTask(task) {
  const row = task && typeof task === 'object' ? task : {};
  const topParams = row.params && typeof row.params === 'object' ? row.params : null;
  const definitionParams = row.definition?.params && typeof row.definition.params === 'object'
    ? row.definition.params
    : null;
  const params = topParams || definitionParams || {};
  return deserializeGraph(params.workflow);
}

export function buildAutomationUpdatePayload(state) {
  const created = buildAutomationCreatePayload(state);
  const payload = {};
  AUTOMATION_PATCH_FIELDS.forEach((key) => {
    if (Object.hasOwn(created, key) && created[key] !== undefined) {
      payload[key] = created[key];
    }
  });
  return payload;
}

export function hydrateAutomationEditorState(task) {
  const row = task && typeof task === 'object' ? task : {};
  const sched = fromSchedule(row.schedule_type, row.schedule_value);
  const rawConditions = row.conditions ?? row.definition?.conditions;
  const conditions = rawConditions && typeof rawConditions === 'object' && !Array.isArray(rawConditions)
    ? rawConditions
    : {};
  const preset = Array.isArray(conditions.preset) ? conditions.preset : [];
  const workflow = isWorkflowAutomation(row);
  return {
    editorMode: workflow ? EDITOR_MODE_WORKFLOW : EDITOR_MODE_PROMPT,
    name: String(row.name || ''),
    description: String(row.description || ''),
    symbols: symbolsToInput(row.symbols),
    planType: ['once', 'repeat', 'manual'].includes(row.plan_type) ? row.plan_type : (sched.planType || 'repeat'),
    freq: sched.freq,
    time: sched.time,
    weekdays: Array.isArray(sched.weekdays) && sched.weekdays.length ? [...sched.weekdays] : ['1'],
    cronExpr: sched.cronExpr,
    enabled: row.enabled !== false,
    notifyChannel: normalizeNotifyChannel(row.notify_channel) || '',
    prompt: String(row.prompt || ''),
    graph: workflowGraphFromTask(row),
    logic: conditions.logic || 'AND',
    action: conditions.action || 'brief',
    conds: Object.fromEntries(preset.filter(Boolean).map((key) => [String(key), true])),
    customCondition: String(conditions.custom || ''),
    template: null,
    timezone: row.timezone || 'Asia/Shanghai',
    params: row.params || row.definition?.params || {},
  };
}


/** PATCH keeps legacy task kind and unrelated params; editor mode changes are explicit. */
export function buildBotAutomationPatch(state, original) {
  const payload = buildAutomationUpdatePayload(state);
  const params = { ...(original?.params || original?.definition?.params || {}), ...(payload.params || {}) };
  if (state.editorMode === EDITOR_MODE_PROMPT) {
    payload.task_type = isWorkflowAutomation(original) ? 'CUSTOM' : (original.task_type || 'CUSTOM');
    delete params.workflow;
    payload.prompt = String(state.prompt || '').trim();
  }
  const initial = hydrateAutomationEditorState(original);
  if (['planType', 'freq', 'time', 'cronExpr', 'weekdays'].every((key) => JSON.stringify(state[key]) === JSON.stringify(initial[key]))) {
    payload.schedule_type = original.schedule_type;
    payload.schedule_value = original.schedule_value;
  }
  payload.params = params;
  return payload;
}
