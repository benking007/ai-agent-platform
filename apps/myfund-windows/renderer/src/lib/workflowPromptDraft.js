import { DATA_FACTORS } from '../data/dataFactors.js';
import { DATA_INTERFACES } from '../data/dataInterfaces.js';
import { DISPLAY_NODE_TYPES, displayDataValid } from './workflowSimpleChain.js';

const INTERFACES_BY_KEY = new Map(DATA_INTERFACES.map((item) => [item.key, item]));
const FACTORS_BY_KEY = new Map(DATA_FACTORS.map((item) => [item.key, item]));
const SKIP_TYPES = new Set(['prompt', 'output', 'notify']);
const MAX_CLIP_CHARS = 800;

function text(value) {
  return typeof value === 'string' ? value.trim() : '';
}

function pick(data, keys) {
  const out = {};
  for (const key of keys) {
    if (data[key] !== undefined) out[key] = data[key];
  }
  return out;
}

function clipRecord(data) {
  if (!data || typeof data !== 'object' || Array.isArray(data)) return {};
  const out = {};
  for (const [key, value] of Object.entries(data)) {
    if (value == null || value === '') continue;
    if (typeof value === 'string') {
      out[key] = value.length > 400 ? value.slice(0, 400) : value;
      continue;
    }
    if (typeof value === 'number' || typeof value === 'boolean') {
      out[key] = value;
      continue;
    }
    try {
      const raw = JSON.stringify(value);
      if (raw && raw.length <= MAX_CLIP_CHARS) out[key] = value;
    } catch {
      // drop values that cannot be serialized
    }
  }
  return out;
}

function collectUpstreamItem(node) {
  const type = node?.type;
  const data = node?.data && typeof node.data === 'object' && !Array.isArray(node.data) ? node.data : {};
  if (!type || SKIP_TYPES.has(type)) return null;
  if (DISPLAY_NODE_TYPES.includes(type)) {
    const keys = type === 'product' ? ['symbol']
      : type === 'indicator' ? ['field', 'op', 'value', 'value2']
        : ['intervalSec', 'dailyLimit', 'offHours'];
    const picked = pick(data, keys);
    if (!displayDataValid(type, picked)) return null;
    const item = { type, ...picked };
    const name = text(data.name);
    if (type === 'product' && name) item.name = name.slice(0, 200);
    return item;
  }
  if (type === 'data_api') {
    const apiKey = text(data.apiKey);
    if (!apiKey) return null;
    const api = INTERFACES_BY_KEY.get(apiKey);
    const endpoint = api?.path || text(data.endpoint);
    const label = api?.labelZh || text(data.apiLabel);
    const labelEn = api?.labelEn || text(data.apiLabelEn);
    const note = text(api?.note);
    return {
      type,
      apiKey,
      ...(endpoint ? { endpoint } : {}),
      ...(label ? { label } : {}),
      ...(labelEn ? { labelEn } : {}),
      ...(note ? { note } : {}),
    };
  }
  if (type === 'data_factor') {
    const factorKey = text(data.factorKey);
    if (!factorKey) return null;
    const factor = FACTORS_BY_KEY.get(factorKey);
    const label = factor?.labelZh || text(data.factorLabel);
    const labelEn = factor?.labelEn || text(data.factorLabelEn);
    const item = { type, factorKey };
    if (data.window != null && data.window !== '') item.window = data.window;
    if (label) item.label = label;
    if (labelEn) item.labelEn = labelEn;
    if (factor?.unit) item.unit = factor.unit;
    return item;
  }
  if (type === 'data_script') {
    const scriptKey = text(data.scriptKey);
    if (!scriptKey) return null;
    const item = { type, scriptKey };
    const label = text(data.scriptLabel);
    const labelEn = text(data.scriptLabelEn);
    if (label) item.label = label;
    if (labelEn) item.labelEn = labelEn;
    return item;
  }
  if (type === 'gate') {
    const field = text(data.field);
    const op = text(data.op);
    if (!field || !op) return null;
    const item = { type, field, op };
    const compareField = text(data.compareField);
    if (compareField) item.compareField = compareField;
    else if (data.value !== undefined && data.value !== '') item.value = data.value;
    if (data.value2 !== undefined) item.value2 = data.value2;
    return item;
  }
  if (type === 'watch') {
    const scriptKey = text(data.scriptKey);
    const field = text(data.field);
    if (!scriptKey && !field) return null;
    const item = { type };
    if (scriptKey) item.scriptKey = scriptKey;
    if (field) item.field = field;
    const op = text(data.op);
    if (op) item.op = op;
    const compareField = text(data.compareField);
    if (compareField) item.compareField = compareField;
    else if (data.value !== undefined && data.value !== '') item.value = data.value;
    if (data.value2 !== undefined) item.value2 = data.value2;
    if (Number.isFinite(data.intervalSec)) item.intervalSec = data.intervalSec;
    if (typeof data.offHours === 'boolean') item.offHours = data.offHours;
    if (Number.isFinite(data.dailyLimit)) item.dailyLimit = data.dailyLimit;
    const label = text(data.scriptLabel);
    if (label) item.label = label;
    return item;
  }
  if (type === 'branch') {
    const branchKey = text(data.branchKey);
    const cases = Array.isArray(data.cases) ? data.cases : [];
    if (!branchKey && !cases.length) return null;
    const clipped = clipRecord({ ...(branchKey ? { branchKey } : {}), ...(cases.length ? { cases } : {}) });
    return Object.keys(clipped).length ? { type, ...clipped } : null;
  }
  const clipped = clipRecord(data);
  return Object.keys(clipped).length ? { type, ...clipped } : null;
}

/** Traverse incoming edges only. Collect every valid ancestor; do not drop extras when several nodes share a type. */
export function promptDraftContext(graph, nodeId) {
  const nodes = new Map((graph?.nodes || []).map((node) => [node.id, node]));
  if (nodes.get(nodeId)?.type !== 'prompt') return null;
  const parents = new Map();
  for (const edge of graph?.edges || []) {
    if (!parents.has(edge.target)) parents.set(edge.target, []);
    parents.get(edge.target).push(edge.source);
  }
  const seen = new Set([nodeId]);
  const queue = [...(parents.get(nodeId) || [])];
  const upstream = [];
  for (let i = 0; i < queue.length; i += 1) {
    const id = queue[i];
    if (id === nodeId) return null;
    if (seen.has(id)) continue;
    seen.add(id);
    const node = nodes.get(id);
    if (!node) return null;
    const item = collectUpstreamItem(node);
    if (item) upstream.push(item);
    queue.push(...(parents.get(id) || []));
  }
  return upstream.length ? { upstream } : null;
}

export const confirmPromptOverwrite = (message) => globalThis.confirm(message);

export async function requestPromptDraft(payload) {
  const { api } = await import('../api/client.js');
  return api.post('/automations/prompt-draft', payload, { timeoutMs: 35000 });
}
