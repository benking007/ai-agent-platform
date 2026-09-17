/** Map automation editor state to create/update payloads. Graph JSON lives in params.workflow. */

import { toSchedule } from './automationUtils.js';
import { normalizeNotifyChannel } from './channelUtils.js';
import { normalizeOutputData } from './workflowGraph.js';

export const EDITOR_MODE_PROMPT = 'prompt';
export const EDITOR_MODE_WORKFLOW = 'workflow';

/** New-automation default is workflow; an explicit `?mode=prompt|workflow` wins. */
export function resolveNewEditorMode(search) {
  const raw = search == null ? '' : String(search);
  const params = new URLSearchParams(raw.startsWith('?') ? raw.slice(1) : raw);
  const mode = String(params.get('mode') || '').trim().toLowerCase();
  if (mode === EDITOR_MODE_PROMPT) return EDITOR_MODE_PROMPT;
  return EDITOR_MODE_WORKFLOW;
}

export const WORKFLOW_NODE_TYPES = [
  'prompt',
  'data_api',
  'data_factor',
  'data_script',
  'gate',
  'watch',
  'output',
  'notify',
];

export const EMPTY_WORKFLOW_GRAPH = {
  version: 1,
  mode: 'workflow',
  nodes: [],
  edges: [],
};

export function emptyWorkflowGraph() {
  return {
    version: 1,
    mode: 'workflow',
    nodes: [],
    edges: [],
  };
}

export function presetConditionsOf(template) {
  const raw = template?.card_config?.conditions || template?.conditions || [];
  if (!Array.isArray(raw)) return [];
  return raw.filter((item) => item && item.key && item.key !== 'custom');
}

export function templatePromptOf(template) {
  return String(template?.prompt ?? template?.preset_prompt ?? template?.template_prompt ?? '');
}

export function parseSymbols(input) {
  if (Array.isArray(input)) {
    return input.map((item) => String(item).trim()).filter(Boolean);
  }
  return String(input || '')
    .split(/[,，\n]+/)
    .map((item) => item.trim())
    .filter(Boolean);
}

export function symbolsToInput(symbols) {
  return parseSymbols(symbols).join(', ');
}

function cloneNode(node) {
  const src = node && typeof node === 'object' ? node : {};
  const position = src.position && typeof src.position === 'object' ? src.position : {};
  const data = src.data && typeof src.data === 'object' ? src.data : {};
  return {
    id: String(src.id || ''),
    type: String(src.type || ''),
    position: {
      x: Number(position.x) || 0,
      y: Number(position.y) || 0,
    },
    data: src.type === 'output' ? normalizeOutputData(data) : { ...data },
  };
}

function cloneEdge(edge) {
  const src = edge && typeof edge === 'object' ? edge : {};
  return {
    id: String(src.id || ''),
    source: String(src.source || ''),
    target: String(src.target || ''),
  };
}

export function cloneWorkflowGraph(graph) {
  const src = graph && typeof graph === 'object' ? graph : emptyWorkflowGraph();
  return {
    version: Number(src.version) === 1 ? 1 : 1,
    mode: 'workflow',
    nodes: Array.isArray(src.nodes) ? src.nodes.map(cloneNode) : [],
    edges: Array.isArray(src.edges) ? src.edges.map(cloneEdge) : [],
  };
}

export function defaultNodeData(type) {
  if (type === 'prompt') return { text: '' };
  if (type === 'data_api') return { endpoint: '', endpointParams: '' };
  if (type === 'data_factor') return { factorKey: '', window: '' };
  if (type === 'output') return normalizeOutputData();
  if (type === 'notify') return { channel: '', template: '' };
  if (type === 'data_script') return { scriptKey: '', params: {} };
  if (type === 'gate') return { field: '', op: '', value: '', onMiss: 'silent' };
  if (type === 'watch') {
    return {
      scriptKey: '', params: {}, intervalSec: 300, field: '', op: '', value: '',
      cooldownSec: 1800, action: 'trigger_run',
    };
  }
  return {};
}

export function createWorkflowNode(type, index = 0) {
  const kind = WORKFLOW_NODE_TYPES.includes(type) ? type : 'prompt';
  const i = Math.max(0, Number(index) || 0);
  return {
    id: `${kind}-${i + 1}`,
    type: kind,
    position: { x: 80 + (i % 4) * 200, y: 80 + Math.floor(i / 4) * 140 },
    data: defaultNodeData(kind),
  };
}

export function addWorkflowNode(graph, type) {
  const next = cloneWorkflowGraph(graph);
  next.nodes.push(createWorkflowNode(type, next.nodes.length));
  return next;
}

function nodeTitle(data) {
  return String(data?.title || '').trim();
}

export function assembleWorkflowPrompt(graph) {
  const nodes = Array.isArray(graph?.nodes) ? graph.nodes : [];
  const parts = [];

  nodes.filter((node) => node?.type === 'prompt').forEach((node) => {
    const text = String(node.data?.text || '').trim();
    if (text) parts.push(text);
  });

  nodes.filter((node) => node?.type === 'data_api').forEach((node) => {
    const data = node.data || {};
    const title = nodeTitle(data);
    const endpoint = String(data.endpoint || '').trim();
    const rawParams = data.endpointParams ?? data.params;
    const paramsText = rawParams == null || rawParams === ''
      ? ''
      : (typeof rawParams === 'string' ? rawParams.trim() : JSON.stringify(rawParams));
    const bits = [
      title || 'data_api',
      endpoint && `endpoint=${endpoint}`,
      paramsText && `params=${paramsText}`,
    ].filter(Boolean);
    if (bits.length) parts.push(bits.join(' · '));
  });

  nodes.filter((node) => node?.type === 'data_factor').forEach((node) => {
    const data = node.data || {};
    const title = nodeTitle(data);
    const key = String(data.factorKey || data.key || '').trim();
    const window = String(data.window || '').trim();
    const bits = [
      title || 'data_factor',
      key && `factor=${key}`,
      window && `window=${window}`,
    ].filter(Boolean);
    if (bits.length) parts.push(bits.join(' · '));
  });

  nodes.filter((node) => node?.type === 'data_script').forEach((node) => {
    const data = node.data || {};
    const key = String(data.scriptKey || '').trim();
    const rawParams = data.params;
    const paramsText = rawParams == null || rawParams === ''
      ? ''
      : (typeof rawParams === 'string' ? rawParams.trim() : JSON.stringify(rawParams));
    const bits = [
      'data_script',
      key && `script=${key}`,
      paramsText && `params=${paramsText}`,
    ].filter(Boolean);
    if (bits.length) parts.push(bits.join(' · '));
  });

  nodes.filter((node) => node?.type === 'gate').forEach((node) => {
    const data = node.data || {};
    const bits = [
      'gate',
      data.field && `field=${data.field}`,
      data.op && `op=${data.op}`,
      data.value != null && data.value !== '' && `value=${data.value}`,
      'onMiss=silent',
    ].filter(Boolean);
    if (bits.length) parts.push(bits.join(' · '));
  });

  nodes.filter((node) => node?.type === 'watch').forEach((node) => {
    const data = node.data || {};
    const bits = [
      'watch',
      data.scriptKey && `script=${data.scriptKey}`,
      data.intervalSec != null && `intervalSec=${data.intervalSec}`,
      data.field && `field=${data.field}`,
      data.op && `op=${data.op}`,
      data.action && `action=${data.action}`,
    ].filter(Boolean);
    if (bits.length) parts.push(bits.join(' · '));
  });

  nodes.filter((node) => node?.type === 'output').forEach((node) => {
    const data = normalizeOutputData(node.data);
    const lines = [`Output format: ${data.format}`];
    if (data.supplement.trim()) lines.push(data.supplement.trim());
    parts.push(lines.join('\n'));
  });

  return parts.join('\n\n').trim();
}

export function notifyChannelFromGraph(graph, fallback) {
  const nodes = Array.isArray(graph?.nodes) ? graph.nodes : [];
  const notify = [...nodes].reverse().find((node) => node?.type === 'notify');
  return normalizeNotifyChannel(notify?.data?.channel) || normalizeNotifyChannel(fallback);
}

export function outputContractFromGraph(graph) {
  const nodes = Array.isArray(graph?.nodes) ? graph.nodes : [];
  const output = [...nodes].reverse().find((node) => node?.type === 'output');
  if (!output) return undefined;
  const data = normalizeOutputData(output.data);
  const result = { format: data.format };
  if (data.supplement.trim()) result.instructions = [data.supplement.trim()];
  return result;
}

function hasCycle(nodes, edges) {
  const ids = new Set((nodes || []).map((node) => node.id).filter(Boolean));
  const outgoing = new Map();
  ids.forEach((id) => outgoing.set(id, []));
  (edges || []).forEach((edge) => {
    if (!ids.has(edge.source) || !ids.has(edge.target)) return;
    outgoing.get(edge.source).push(edge.target);
  });
  const visiting = new Set();
  const visited = new Set();
  const walk = (id) => {
    if (visiting.has(id)) return true;
    if (visited.has(id)) return false;
    visiting.add(id);
    for (const next of outgoing.get(id) || []) {
      if (walk(next)) return true;
    }
    visiting.delete(id);
    visited.add(id);
    return false;
  };
  for (const id of ids) {
    if (walk(id)) return true;
  }
  return false;
}

export function workflowWarningKeys(graph) {
  const next = cloneWorkflowGraph(graph);
  const keys = [];
  if (!next.nodes.length) keys.push('warnEmpty');
  if (next.nodes.length && !next.nodes.some((node) => node.type === 'output')) {
    keys.push('warnNoOutput');
  }
  const linked = new Set();
  next.edges.forEach((edge) => {
    if (edge.source) linked.add(edge.source);
    if (edge.target) linked.add(edge.target);
  });
  if (next.nodes.length > 1 && next.nodes.some((node) => node.id && !linked.has(node.id))) {
    keys.push('warnIsolated');
  }
  if (hasCycle(next.nodes, next.edges)) keys.push('warnCycle');
  return keys;
}

function scheduleFromState(state = {}) {
  return toSchedule(
    state.planType || 'repeat',
    state.freq || 'daily',
    state.time || '18:00',
    state.weekdays || ['1'],
    state.cronExpr,
  );
}

function sharedFields(state = {}) {
  const { schedule_type, schedule_value, plan_type } = scheduleFromState(state);
  const payload = {
    name: String(state.name || '').trim(),
    description: String(state.description || '').trim(),
    symbols: parseSymbols(state.symbols),
    schedule_type,
    schedule_value,
    plan_type: plan_type || state.planType || 'repeat',
    enabled: state.enabled !== false,
  };
  const timezone = String(state.timezone || '').trim();
  if (timezone) payload.timezone = timezone;
  return payload;
}

export function buildPromptModePayload(state = {}) {
  const template = state.template || null;
  const taskType = template?.task_type ?? 'CUSTOM';
  const templateConfig = template?.card_config || {};
  const templateParams = {
    ...(template?.var_defaults || {}),
    ...(templateConfig.params || {}),
    ...(template?.params || {}),
  };
  const conditionList = presetConditionsOf(template);
  const configuredConditions = templateConfig.conditions ?? template?.conditions;
  const logic = state.logic || 'AND';
  const action = state.action || 'brief';
  const conds = state.conds && typeof state.conds === 'object' ? state.conds : {};
  const customCondition = String(state.customCondition || '').trim();
  const selectedConditions = conditionList.length ? {
    logic,
    preset: conditionList.filter((condition) => conds[condition.key]).map((condition) => condition.key),
    custom: customCondition,
    action,
  } : (
    configuredConditions && (!Array.isArray(configuredConditions) || configuredConditions.length)
      ? configuredConditions
      : undefined
  );
  const params = {
    ...templateParams,
    ...(conditionList.length ? { condition_logic: logic, action } : {}),
  };
  const payload = {
    ...sharedFields(state),
    task_type: taskType,
    source: template?.creationSource || (template ? 'template' : 'custom'),
    notify_channel: normalizeNotifyChannel(state.notifyChannel),
  };
  if (template) payload.template_id = String(template.key || template.id);
  if (Object.keys(params).length) payload.params = params;
  if (selectedConditions) payload.conditions = selectedConditions;
  const universe = template?.universe || templateConfig.universe;
  if (universe) payload.universe = universe;
  if (templateConfig.required_dimensions || template?.required_dimensions) {
    payload.required_dimensions = templateConfig.required_dimensions || template.required_dimensions;
  }
  if (templateConfig.optional_dimensions || template?.optional_dimensions) {
    payload.optional_dimensions = templateConfig.optional_dimensions || template.optional_dimensions;
  }
  if (templateConfig.metrics || template?.metrics) {
    payload.metrics = templateConfig.metrics || template.metrics;
  }
  if (templateConfig.output_contract || template?.output_contract) {
    payload.output_contract = templateConfig.output_contract || template.output_contract;
  }
  if (templateConfig.data_plan || template?.data_plan) {
    payload.data_plan = templateConfig.data_plan || template.data_plan;
  }
  if (templateConfig.plugin || template?.plugin) {
    payload.plugin = templateConfig.plugin || template.plugin;
  }
  const prompt = String(state.prompt || templatePromptOf(template) || '').trim();
  if (prompt) payload.prompt = prompt;
  return payload;
}

export function buildWorkflowModePayload(state = {}) {
  const graph = cloneWorkflowGraph(state.graph);
  const params = {
    ...(state.params && typeof state.params === 'object' ? state.params : {}),
    workflow: graph,
  };
  const payload = {
    ...sharedFields(state),
    task_type: 'workflow',
    source: 'workflow',
    params,
    prompt: assembleWorkflowPrompt(graph),
    notify_channel: notifyChannelFromGraph(graph, state.notifyChannel),
  };
  const outputContract = outputContractFromGraph(graph);
  if (outputContract) payload.output_contract = outputContract;
  return payload;
}

export function buildAutomationCreatePayload(state = {}) {
  if (state.editorMode === EDITOR_MODE_WORKFLOW) return buildWorkflowModePayload(state);
  return buildPromptModePayload(state);
}

/** Pre-dialog checks: prompt text in prompt mode; empty/cyclic graph in workflow mode. */
export function validateAutomationEditorDraft(state = {}) {
  if (state.editorMode === EDITOR_MODE_WORKFLOW) {
    const keys = workflowWarningKeys(state.graph);
    if (keys.includes('warnEmpty')) return { ok: false, errorKey: 'autoEditor.warnEmpty' };
    if (keys.includes('warnCycle')) return { ok: false, errorKey: 'autoEditor.warnCycle' };
    return { ok: true, errorKey: '' };
  }
  const prompt = String(state.prompt || templatePromptOf(state.template) || '').trim();
  if (!prompt) return { ok: false, errorKey: 'autoEditor.promptRequired' };
  return { ok: true, errorKey: '' };
}

/** Dialog form checks: name / cron from the save dialog, not the page draft. */
export function validateAutomationEditorState(state = {}) {
  const name = String(state.name || '').trim();
  if (!name) return { ok: false, errorKey: 'autoEditor.nameRequired' };
  if ((state.planType || 'repeat') === 'repeat'
    && (state.freq || 'daily') === 'custom' && !String(state.cronExpr || '').trim()) {
    return { ok: false, errorKey: 'automations.cronRequired' };
  }
  return { ok: true, errorKey: '' };
}
