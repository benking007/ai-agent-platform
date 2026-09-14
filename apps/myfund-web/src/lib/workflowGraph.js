import dagre from '@dagrejs/dagre';

export const NODE_TYPES = Object.freeze(['prompt', 'data_api', 'data_factor', 'output', 'notify']);
export const NODE_WIDTH = 224;
export const NODE_HEIGHT = 104;
export const WORKFLOW_DRAG_TYPE = 'application/x-myfund-workflow-node';
export const NODE_LABEL_KEYS = Object.freeze({
  prompt: 'nodePrompt', data_api: 'nodeDataApi', data_factor: 'nodeDataFactor',
  output: 'nodeOutput', notify: 'nodeNotify',
});

const record = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);
const text = (v, fallback = '') => typeof v === 'string' ? v : fallback;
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

function dataOf(type, input) {
  const d = record(input) ? input : {};
  const base = { title: text(d.title) };
  switch (type) {
    case 'data_api': return { ...base, endpoint: text(d.endpoint), params: record(d.params) ? jsonValue(d.params) : {} };
    case 'data_factor': return { ...base, factorKey: text(d.factorKey),
      ...(Number.isSafeInteger(d.window) && d.window > 0 ? { window: d.window } : {}) };
    case 'output': return { ...base, format: d.format === 'html' ? 'html' : 'markdown',
      ...(typeof d.contract === 'string' || record(d.contract) ? { contract: jsonValue(d.contract) } : {}) };
    case 'notify': return { ...base, channel: ['wechat', 'feishu', 'dingtalk', 'email', 'qq'].includes(d.channel) ? d.channel : '' };
    default: return { ...base, text: text(d.text),
      ...(typeof d.templateId === 'string' ? { templateId: d.templateId } : {}),
      ...(Array.isArray(d.variables) ? { variables: jsonValue(d.variables) } : {}) };
  }
}

// Only the factory allocates an identity; normalization/layout/validation are deterministic.
export function createNode(type, position) {
  const safeType = typeOf(type);
  const id = globalThis.crypto?.randomUUID?.() || `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
  return { id: `wf-${id}`, type: safeType, position: positionOf(position), data: dataOf(safeType) };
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
      return [{ id, source, target }];
    });
  return { version: 1, mode: 'workflow', nodes, edges };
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

/** Issues are {code, messageKey, nodeId?}; callers localize messageKey. */
export function validateGraph(input) {
  const graph = deserializeGraph(input);
  const errors = [];
  const warnings = [];
  const issue = (code, key, nodeId) => ({ code, messageKey: `autoEditor.${key}`, ...(nodeId ? { nodeId } : {}) });
  if (!graph.nodes.length) errors.push(issue('empty', 'warnEmpty'));
  if (hasCycle(graph)) errors.push(issue('cycle', 'warnCycle'));
  const linked = new Set(graph.edges.flatMap(({ source, target }) => [source, target]));
  const sources = new Set(graph.edges.map(({ source }) => source));
  for (const node of graph.nodes) {
    if (!linked.has(node.id)) warnings.push(issue('isolated', 'warnIsolated', node.id));
    if (node.type === 'prompt' && !node.data.text.trim()) warnings.push(issue('prompt_empty', 'warnEmpty', node.id));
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
