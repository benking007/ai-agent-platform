import { DISPLAY_NODE_TYPES, displayNodeData, indicatorSummary } from './workflowSimpleChain.js';
import dagre from '@dagrejs/dagre';
import { DATA_INTERFACES } from '../data/dataInterfaces.js';
import { DATA_FACTORS } from '../data/dataFactors.js';
import {
  formatGateExpression,
  formatWatchSummary,
  normalizeDataScriptData,
  normalizeGateData,
  normalizeWatchData,
  scriptLabelOf,
} from './workflowScheduler.js';
import { WORKFLOW_NODE_CONTRACT as CONTRACT } from './workflowContract.js';

// Node identity, ports and link rules all derive from the shared contract (ADR-0001).
// Contract key order is the palette order.
const NODE_SPECS = CONTRACT.node_types;
export const NODE_TYPES = Object.freeze(Object.keys(NODE_SPECS));
/** Drag-source list; gate / branch stay hidden but remain in NODE_TYPES for loaded graphs. */
export const PALETTE_NODE_TYPES = Object.freeze(
  NODE_TYPES.filter((type) => NODE_SPECS[type].palette),
);
export const SINGLETON_NODE_TYPES = Object.freeze(
  NODE_TYPES.filter((type) => NODE_SPECS[type].singleton),
);
export const NOTIFY_CHANNELS = Object.freeze([...CONTRACT.notify_channels]);
export const OUTPUT_FORMATS = Object.freeze([...CONTRACT.output_formats]);

export function canAddNode(graph, type) {
  return PALETTE_NODE_TYPES.includes(type)
    && (!SINGLETON_NODE_TYPES.includes(type) || !graph.nodes.some((node) => node.type === type));
}
export const PORT_TYPES = Object.freeze([...CONTRACT.port_types]);
const ports = (inputs, outputs) => Object.freeze({ inputs: Object.freeze(inputs), outputs: Object.freeze(outputs) });
const NODE_PORTS = Object.freeze(Object.fromEntries(
  NODE_TYPES.map((type) => [type, ports([...NODE_SPECS[type].ports.inputs], [...NODE_SPECS[type].ports.outputs])]),
));
const EMPTY_PORTS = ports([], []);
export const nodePorts = (type) => Object.hasOwn(NODE_PORTS, type) ? NODE_PORTS[type] : EMPTY_PORTS;
/** Backend `parse_workflow` rejects any edge the target type does not declare in `accepts_from`. */
export function edgeAllowed(sourceType, targetType) {
  const spec = Object.hasOwn(NODE_SPECS, targetType) ? NODE_SPECS[targetType] : null;
  return Boolean(spec && spec.accepts_from.includes(sourceType));
}
const interfacesByKey = new Map(DATA_INTERFACES.map((item) => [item.key, item]));
const factorsByKey = new Map(DATA_FACTORS.map((item) => [item.key, item]));
export const NODE_WIDTH = 224;
export const NODE_HEIGHT = 104;
export const WORKFLOW_DRAG_TYPE = 'application/x-myfund-workflow-node';
export const NODE_LABEL_KEYS = Object.freeze({
  prompt: 'nodePrompt', data_api: 'nodeDataApi', data_factor: 'nodeDataFactor',
  output: 'nodeOutput', notify: 'nodeNotify',
});
const SCHEDULER_LABEL_KEYS = Object.freeze({
  product: 'flow.product.label', indicator: 'flow.indicator.label', trigger: 'flow.trigger.label',
  data_script: 'workflowNode.nodeDataScript',
  gate: 'workflowNode.nodeGate',
  watch: 'workflowNode.nodeWatch',
  branch: 'workflowNode.nodeBranch',
});

export function nodeLabelKey(type) {
  if (NODE_LABEL_KEYS[type]) return `autoEditor.${NODE_LABEL_KEYS[type]}`;
  return SCHEDULER_LABEL_KEYS[type] || 'autoEditor.nodePrompt';
}

const record = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);
const text = (v, fallback = '') => typeof v === 'string' ? v : fallback;
export const SCREEN_CONDITION_OPS = Object.freeze([
  'gt', 'gte', 'lt', 'lte', 'eq', 'ne', 'between', 'crosses_above', 'crosses_below',
]);
const SCREEN_OP_SET = new Set(SCREEN_CONDITION_OPS);
const UNIT_I18N = Object.freeze({
  percent: 'unitPercent',
  ratio: 'unitRatio',
  yuan: 'unitYuan',
  wan_yuan: 'unitWanYuan',
  count: 'unitCount',
  boolean: 'unitBoolean',
  percentile: 'unitPercentile',
  percentage_point: 'unitPercentagePoint',
  score: 'unitScore',
});

export function isScreenSpecFactor(factor) {
  return typeof factor?.source === 'string' && factor.source.startsWith('screen_spec/');
}

export function screenFactorOps(factor) {
  const listed = Array.isArray(factor?.ops) ? factor.ops : SCREEN_CONDITION_OPS;
  return listed.filter((op) => SCREEN_OP_SET.has(op));
}

export function screenFactorValueType(factor) {
  if (factor?.valueType === 'boolean' || factor?.valueType === 'enum' || factor?.valueType === 'number') {
    return factor.valueType;
  }
  if (Array.isArray(factor?.enumOptions) && factor.enumOptions.length) return 'enum';
  if (Array.isArray(factor?.units) && factor.units.includes('boolean')) return 'boolean';
  return 'number';
}

export function screenFactorUnits(factor) {
  return Array.isArray(factor?.units)
    ? factor.units.filter((unit) => typeof unit === 'string' && unit.trim())
    : [];
}

export function screenUnitLabelKey(unit) {
  return UNIT_I18N[unit] ? `workflowNode.${UNIT_I18N[unit]}` : '';
}

/** Derive symbol-field semantics from catalog source / keywords / unit category. */
export function factorSymbolKind(factor) {
  const source = String(factor?.source || '');
  const key = String(factor?.key || '');
  const category = String(factor?.unit || '');
  const keywords = Array.isArray(factor?.keywords) ? factor.keywords : [];
  const joined = keywords.filter((item) => typeof item === 'string').join(' ');
  if (source === 'factor_catalog/gold' || source === 'factor_catalog/silver') return 'metal';
  if (key.startsWith('mkt_')) return 'market';
  if (/黄金|白银|贵金属/.test(joined) && (category === 'Commodity' || /gold|silver/.test(source))) return 'metal';
  return 'security';
}

export function isUnsupportedFactorWindow(factor, window) {
  if (!window) return false;
  if (factor?.supported === false) return true;
  return Array.isArray(factor?.unsupportedWindows) && factor.unsupportedWindows.includes(String(window));
}

export function unsupportedWindowReasonKey(factor) {
  return typeof factor?.unsupportedReason === 'string' && factor.unsupportedReason.trim()
    ? `workflowNode.${factor.unsupportedReason.trim()}`
    : 'workflowNode.unsupportedWindow';
}

function coerceConditionScalar(value, op) {
  if (typeof value === 'boolean') return value;
  if (typeof value === 'number' && Number.isFinite(value)) return value;
  if (typeof value === 'string' && value.trim()) {
    const number = Number(value.trim());
    if (Number.isFinite(number)) return number;
    if (op === 'eq' || op === 'ne') return value.trim();
  }
  return undefined;
}

export function normalizeFactorCondition(raw) {
  if (!record(raw)) return undefined;
  const op = text(raw.op).trim();
  if (!SCREEN_OP_SET.has(op)) return undefined;
  let value;
  if (op === 'between') {
    const pair = Array.isArray(raw.value) ? raw.value : [];
    if (pair.length !== 2) return undefined;
    const low = coerceConditionScalar(pair[0], op);
    const high = coerceConditionScalar(pair[1], op);
    if (typeof low !== 'number' || typeof high !== 'number') return undefined;
    value = [low, high];
  } else {
    value = coerceConditionScalar(raw.value, op);
    if (value === undefined) return undefined;
  }
  const condition = { op, value };
  if (raw.sort === 'asc' || raw.sort === 'desc') condition.sort = raw.sort;
  return condition;
}
const coordinate = (v) => typeof v === 'number' && Number.isFinite(v) ? v : 0;
const typeOf = (v) => NODE_TYPES.includes(v) ? v : 'prompt';
const positionOf = (v) => ({ x: coordinate(v?.x), y: coordinate(v?.y) });

// JSON values only; malformed/circular legacy payloads cannot poison persistence.
function jsonValue(value, seen = new Set(), depth = 0) {
  if (value === null || typeof value === 'string' || typeof value === 'boolean') return value;
  if (typeof value === 'number') return Number.isFinite(value) ? value : null;
  if (typeof value !== 'object' || seen.has(value) || depth > 40) return null;
  seen.add(value);
  const result = Array.isArray(value)
    ? value.map((v) => jsonValue(v, seen, depth + 1))
    : Object.fromEntries(Object.entries(value).filter(([k]) => !['__proto__', 'constructor', 'prototype'].includes(k))
      .map(([k, v]) => [k, jsonValue(v, seen, depth + 1)]));
  seen.delete(value);
  return result;
}

export function normalizeOutputData(input) {
  const d = record(input) ? input : {};
  const legacy = typeof d.contract === 'string' ? d.contract
    : record(d.contract) ? JSON.stringify(jsonValue(d.contract), null, 2) : '';
  const template = text(d.template);
  const chapters = Array.isArray(d.skeleton)
    ? d.skeleton.filter((item) => typeof item === 'string').map((item) => item.trim()).filter(Boolean) : [];
  // Keep original text/indentation; discard legacy keys so reloading cannot append them again.
  const supplement = [text(d.supplement), template, legacy !== template ? legacy : '', text(d.style),
    chapters.length ? `章节：${chapters.join(' → ')}` : '']
    .filter((item) => item.trim()).join('\n');
  const schema = record(d.schema) ? jsonValue(d.schema) : undefined;
  return {
    format: OUTPUT_FORMATS.includes(d.format) ? d.format : OUTPUT_FORMATS[0],
    supplement,
    ...(schema ? { schema } : {}),
  };
}

export function normalizeBranchData(input) {
  const d = record(input) ? input : {};
  const cases = Array.isArray(d.cases)
    ? d.cases.filter(record).map((item) => ({
      when: record(item.when) ? jsonValue(item.when) : {},
      target: text(item.target).trim(),
    })).filter((item) => item.target)
    : [];
  return { cases };
}

export function nodeSummary(type, data, t, lang = 'zh') {
  const d = record(data) ? data : {};
  const empty = t('autoEditor.nodeSummaryEmpty');
  const catalogLabel = (item, prefix) => lang === 'en'
    ? item?.labelEn || d[`${prefix}LabelEn`] || item?.labelZh || d[`${prefix}Label`]
    : item?.labelZh || d[`${prefix}Label`];
  switch (type) {
    case 'product': return d.symbol || t('flow.product.hint');
    case 'indicator': return indicatorSummary(d, t, lang);
    case 'trigger': return t('flow.trigger.summary', { seconds: d.intervalSec, limit: d.dailyLimit === 0 ? t('flow.trigger.noLimit') : d.dailyLimit });
    case 'prompt': {
      const chars = Array.from(text(d.text).trim().replace(/\s+/g, ' '));
      return chars.length ? `${chars.slice(0, 32).join('')}${chars.length > 32 ? '…' : ''}` : empty;
    }
    case 'data_api': return catalogLabel(interfacesByKey.get(d.apiKey), 'api') || empty;
    case 'data_factor': return catalogLabel(factorsByKey.get(d.factorKey), 'factor') || empty;
    case 'output': {
      const output = normalizeOutputData(d);
      const format = t(output.format === 'html' ? 'autoEditor.formatHtml' : 'autoEditor.formatMarkdown');
      // Reuse the frozen two-part summary translation without changing existing i18n entries.
      return output.supplement.trim() ? t('autoEditor.summaryOutput', {
        delivery: format, format: t('autoEditor.summarySupplemented'),
      }) : format;
    }
    case 'notify': return d.channel
      ? t('workflowNode.notifySummary', { channel: t(`settings.platform.${d.channel}`), shape: t('workflowNode.notifySummaryShape') })
      : empty;
    case 'data_script': return scriptLabelOf(d, lang) || empty;
    case 'gate': {
      const expression = formatGateExpression(d, t);
      return expression === '— —' ? empty : expression;
    }
    case 'watch': return scriptLabelOf(d, lang) || d.intervalSec
      ? formatWatchSummary(d, t, lang)
      : empty;
    case 'branch': {
      const cases = Array.isArray(d.cases) ? d.cases.filter(record) : [];
      return cases.length ? t('workflowNode.branchSummary', { count: String(cases.length) }) : empty;
    }
    default: return empty;
  }
}

function dataOf(type, input) {
  const d = record(input) ? input : {};
  if (DISPLAY_NODE_TYPES.includes(type)) return displayNodeData(type, d);
  switch (type) {
    case 'data_api': {
      const api = interfacesByKey.get(text(d.apiKey));
      const legacyEndpoint = text(d.legacyEndpoint) || (!api ? text(d.endpoint) : '');
      // The backend reads `method` per node; without it a catalogued POST endpoint is called as GET.
      const method = String(api?.method || d.method || '').toUpperCase();
      return { apiKey: text(d.apiKey), apiLabel: api?.labelZh || text(d.apiLabel), apiLabelEn: api?.labelEn || text(d.apiLabelEn),
        // Derived from the catalog only, for the existing task-prompt serializer.
        ...(api ? { endpoint: api.path } : {}),
        ...(method === 'POST' ? { method } : {}),
        ...(legacyEndpoint ? { legacyEndpoint } : {}),
        params: record(d.params) ? jsonValue(d.params) : {} };
    }
    case 'data_factor': {
      const symbol = text(d.symbol).trim();
      const condition = normalizeFactorCondition(d.condition);
      return { factorKey: text(d.factorKey), factorLabel: text(d.factorLabel), factorLabelEn: text(d.factorLabelEn),
        ...((Number.isSafeInteger(d.window) && d.window > 0) || (typeof d.window === 'string' && d.window.trim()) ? { window: d.window } : {}),
        ...(symbol ? { symbol } : {}),
        ...(condition ? { condition } : {}) };
    }
    case 'output': return normalizeOutputData(d);
    case 'notify': return { channel: NOTIFY_CHANNELS.includes(d.channel) ? d.channel : '' };
    case 'data_script': return normalizeDataScriptData(d);
    case 'gate': return normalizeGateData(d);
    case 'watch': return normalizeWatchData(d);
    case 'branch': return normalizeBranchData(d);
    default: return { text: text(d.text),
      ...(typeof d.templateId === 'string' ? { templateId: d.templateId } : {}),
      ...(Array.isArray(d.variables) ? { variables: jsonValue(d.variables) } : {}),
      ...(typeof d.template === 'string' && d.template.trim() ? { template: d.template } : {}),
      ...(record(d.materials_policy) ? { materials_policy: jsonValue(d.materials_policy) } : {}) };
  }
}

/** Canonical empty `data` for a node type; the single default-shape source for every factory. */
export function defaultNodeData(type) {
  return dataOf(typeOf(type));
}

// Only the factory allocates an identity; normalization/layout/validation are deterministic.
export function createNode(type, position) {
  const safeType = typeOf(type);
  const id = globalThis.crypto?.randomUUID?.() || `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
  return { id: `wf-${id}`, type: safeType, position: positionOf(position), data: dataOf(safeType) };
}

/** Seed only a new editor draft; loading or clearing a graph must never add nodes. */
export function createDefaultWorkflowGraph() {
  return { version: 1, mode: 'workflow', nodes: [createNode('prompt', { x: 80, y: 80 })], edges: [] };
}

/** Accept JSON or a legacy object. UI-only React Flow fields are deliberately stripped. */
export function deserializeGraph(input) {
  let raw = input;
  if (typeof raw === 'string') {
    try { raw = JSON.parse(raw); } catch { raw = {}; }
  }
  if (!record(raw)) raw = {};
  if (!Array.isArray(raw.nodes) && record(raw.graph)) raw = raw.graph;
  const used = new Set();
  const nodes = (Array.isArray(raw.nodes) ? raw.nodes : []).filter(record).map((node, index) => {
    const base = text(node.id) || `node-${index + 1}`;
    let id = base;
    let suffix = 1;
    while (used.has(id)) id = `${base}-${suffix++}`;
    used.add(id);
    const type = typeOf(node.type ?? node.kind);
    return { id, type, position: positionOf(node.position), data: dataOf(type, node.data ?? node.config) };
  });
  const edgeIds = new Set();
  const pairs = new Set();
  const edges = (Array.isArray(raw.edges) ? raw.edges : Array.isArray(raw.links) ? raw.links : [])
    .filter(record).flatMap((edge, index) => {
      const source = text(edge.source);
      const target = text(edge.target);
      const pair = JSON.stringify([source, target]);
      if (!used.has(source) || !used.has(target) || pairs.has(pair)) return [];
      pairs.add(pair);
      const base = text(edge.id) || `edge-${index + 1}`;
      let id = base;
      let suffix = 1;
      while (edgeIds.has(id)) id = `${base}-${suffix++}`;
      edgeIds.add(id);
      const sourceNode = nodes.find((node) => node.id === source);
      const targetNode = nodes.find((node) => node.id === target);
      const inferred = nodePorts(sourceNode.type).outputs.find((port) => nodePorts(targetNode.type).inputs.includes(port));
      return [{ id, source, target,
        // Invalid legacy edges remain visible for validation; missing ports get render anchors.
        sourceHandle: text(edge.sourceHandle) || inferred || nodePorts(sourceNode.type).outputs[0] || 'legacy-output',
        targetHandle: text(edge.targetHandle) || inferred || nodePorts(targetNode.type).inputs[0] || 'legacy-input',
      }];
    });
  const graphSchemaVersion = Number.isInteger(raw.graph_schema_version) ? raw.graph_schema_version : undefined;
  const inputs = record(raw.inputs) ? jsonValue(raw.inputs) : undefined;
  return {
    version: 1,
    mode: 'workflow',
    ...(graphSchemaVersion != null ? { graph_schema_version: graphSchemaVersion } : {}),
    ...(inputs ? { inputs } : {}),
    nodes,
    edges,
  };
}

/** Persist as JSON text; deserializeGraph also accepts the object form. */
export function serializeGraph(graph) {
  return JSON.stringify(deserializeGraph(graph));
}

function hasCycle(graph) {
  const outgoing = new Map(graph.nodes.map(({ id }) => [id, []]));
  const degrees = new Map(graph.nodes.map(({ id }) => [id, 0]));
  graph.edges.forEach(({ source, target }) => {
    outgoing.get(source).push(target);
    degrees.set(target, degrees.get(target) + 1);
  });
  const queue = [...degrees].filter(([, n]) => n === 0).map(([id]) => id);
  for (let i = 0; i < queue.length; i += 1) {
    for (const target of outgoing.get(queue[i])) {
      degrees.set(target, degrees.get(target) - 1);
      if (degrees.get(target) === 0) queue.push(target);
    }
  }
  return queue.length !== graph.nodes.length;
}

function isRenderAnchorHandle(handle) {
  return handle === 'legacy-input' || handle === 'legacy-output';
}

function compatiblePorts(graph, { source, target, sourceHandle, targetHandle }, options = {}) {
  const parent = graph.nodes.find((node) => node.id === source);
  const child = graph.nodes.find((node) => node.id === target);
  if (!parent || !child || source === target) return false;
  const outputs = nodePorts(parent.type).outputs;
  const inputs = nodePorts(child.type).inputs;
  // Render anchors are not port types. An empty side must not invent a mismatch.
  const srcH = isRenderAnchorHandle(sourceHandle) ? '' : sourceHandle;
  const tgtH = isRenderAnchorHandle(targetHandle) ? '' : targetHandle;
  if (options.skipEmptyPorts) {
    const sourceEmpty = !outputs.length && !srcH;
    const targetEmpty = !inputs.length && !tgtH;
    if (sourceEmpty || targetEmpty) return true;
  }
  return outputs.some((port) => inputs.includes(port)
    && (!srcH || srcH === port) && (!tgtH || tgtH === port));
}

function contractAllows(graph, { source, target }) {
  const parent = graph.nodes.find((node) => node.id === source);
  const child = graph.nodes.find((node) => node.id === target);
  return Boolean(parent && child && edgeAllowed(parent.type, child.type));
}

/** Accept node ids or a React Flow connection (including the exact handle ids). */
export function canConnect(input, source, target) {
  const graph = deserializeGraph(input);
  const connection = record(source) ? source : { source, target };
  if (!compatiblePorts(graph, connection)) return false;
  // Ports say "same shape"; the contract says "this pairing runs". Both must hold or saving 422s.
  if (!contractAllows(graph, connection)) return false;
  if (graph.edges.some((edge) => edge.source === connection.source && edge.target === connection.target)) return false;
  return !hasCycle({ ...graph, edges: [...graph.edges, connection] });
}

/** Issues are {code, messageKey, nodeId?}; callers localize messageKey. */
export function validateGraph(input) {
  const graph = deserializeGraph(input);
  const errors = [];
  const warnings = [];
  const issue = (code, key, nodeId) => ({ code, messageKey: `autoEditor.${key}`, ...(nodeId ? { nodeId } : {}) });
  if (!graph.nodes.length) errors.push(issue('empty', 'warnEmpty'));
  if (hasCycle(graph)) errors.push(issue('cycle', 'warnCycle'));
  for (const edge of graph.edges) {
    if (!compatiblePorts(graph, edge, { skipEmptyPorts: true })) {
      errors.push({ ...issue('port_incompatible', 'linkInvalid', edge.target), edgeId: edge.id });
    } else if (!contractAllows(graph, edge)) {
      errors.push({ ...issue('edge_not_allowed', 'linkNotAllowed', edge.target), edgeId: edge.id });
    }
  }
  const linked = new Set(graph.edges.flatMap(({ source, target }) => [source, target]));
  const sources = new Set(graph.edges.map(({ source }) => source));
  for (const node of graph.nodes) {
    if (!linked.has(node.id)) warnings.push(issue('isolated', 'warnIsolated', node.id));
    if (node.type === 'prompt' && !node.data.text.trim() && !text(node.data.template).trim()) {
      warnings.push(issue('prompt_empty', 'warnEmpty', node.id));
    }
  }
  if (!graph.nodes.some((n) => ['output', 'notify'].includes(n.type) && !sources.has(n.id))) {
    warnings.push(issue('no_output', 'warnNoOutput'));
  }
  return { errors, warnings };
}

/** Left-to-right initial arrangement; never mutates the caller's graph. */
export function layoutGraph(input) {
  const graph = deserializeGraph(input);
  if (!graph.nodes.length) return graph;
  const layout = new dagre.graphlib.Graph().setDefaultEdgeLabel(() => ({}));
  layout.setGraph({ rankdir: 'LR', ranksep: 72, nodesep: 36, marginx: 24, marginy: 24 });
  graph.nodes.forEach(({ id }) => layout.setNode(id, { width: NODE_WIDTH, height: NODE_HEIGHT }));
  graph.edges.forEach(({ source, target }) => layout.setEdge(source, target));
  dagre.layout(layout);
  return { ...graph, nodes: graph.nodes.map((node) => {
    const { x, y } = layout.node(node.id);
    return { ...node, position: { x: x - NODE_WIDTH / 2, y: y - NODE_HEIGHT / 2 } };
  }) };
}
