import { DATA_FACTORS } from '../data/dataFactors.js';
import { DATA_INTERFACES } from '../data/dataInterfaces.js';
import { deserializeGraph, isScreenSpecFactor, validateGraph } from './workflowGraph.js';
import { schedulerLinkReasons, schedulerOwnReasons } from './workflowScheduler.js';

export const READINESS_REASONS = Object.freeze([
  'missingApi',
  'missingFactor',
  'missingCondition',
  'missingPrompt',
  'missingFormat',
  'missingChannel',
  'missingScript',
  'missingGateField',
  'missingGateOp',
  'missingGateValue',
  'missingWatchField',
  'missingWatchOp',
  'missingWatchValue',
  'missingWatchInterval',
  'invalidWatchInterval',
  'missingWatchAction',
  'missingUpstream',
  'missingDownstream',
  'isolated',
  'linkInvalid',
  'cycle',
]);

function catalogList(items, fallback) {
  return Array.isArray(items) ? items : fallback;
}

function factorOf(key, factors) {
  return catalogList(factors, DATA_FACTORS).find((item) => item?.key === key);
}

function apiEndpoint(data) {
  const key = String(data?.apiKey || '').trim();
  const listed = DATA_INTERFACES.find((item) => item.key === key);
  return String(data?.endpoint || data?.path || data?.legacyEndpoint || listed?.path || '').trim();
}

function hasCondition(data) {
  const cond = data?.condition && typeof data.condition === 'object' ? data.condition : {};
  const op = String(cond.op || '').trim();
  if (!op) return false;
  const value = cond.value;
  if (Array.isArray(value)) {
    return value.length >= 2 && value[0] != null && value[0] !== '' && value[1] != null && value[1] !== '';
  }
  return value != null && value !== '';
}

function ownReasons(node, factors) {
  const type = node?.type;
  const data = node?.data && typeof node.data === 'object' ? node.data : {};
  const reasons = [];
  if (type === 'data_api' && !apiEndpoint(data)) reasons.push('missingApi');
  if (type === 'data_factor') {
    if (!String(data.factorKey || '').trim()) reasons.push('missingFactor');
    else if (isScreenSpecFactor(factorOf(data.factorKey, factors)) && !hasCondition(data)) {
      reasons.push('missingCondition');
    }
  }
  if (type === 'prompt' && !String(data.text || '').trim()) reasons.push('missingPrompt');
  if (type === 'output' && data.format !== 'markdown' && data.format !== 'html') reasons.push('missingFormat');
  if (type === 'notify' && !String(data.channel || '').trim()) reasons.push('missingChannel');
  reasons.push(...schedulerOwnReasons({ type, data }));
  return reasons;
}

const BAD_EDGE_CODES = new Set(['port_incompatible', 'edge_not_allowed']);

function nodeOnBadEdge(nodeId, topology, validation) {
  return validation.errors.some((issue) => {
    if (!BAD_EDGE_CODES.has(issue.code)) return false;
    if (issue.nodeId === nodeId) return true;
    const edge = topology.edges.find((item) => item.id === issue.edgeId);
    return Boolean(edge && (edge.source === nodeId || edge.target === nodeId));
  });
}

/** Per-node ready lamp: own required fields + legal graph links (validateGraph). */
export function nodeReadiness(graph, node, factors = DATA_FACTORS) {
  const topology = deserializeGraph(graph);
  const incoming = node && typeof node === 'object' ? node : {};
  const topoNode = topology.nodes.find((item) => item.id === incoming.id);
  const current = {
    id: incoming.id || topoNode?.id,
    type: incoming.type || topoNode?.type,
    data: incoming.data != null ? incoming.data : (topoNode?.data || {}),
  };
  const reasons = ownReasons(current, factors);
  const validation = validateGraph(topology);
  if (validation.errors.some((issue) => issue.code === 'cycle')) reasons.push('cycle');
  const linked = new Set(topology.edges.flatMap((edge) => [edge.source, edge.target]));
  if (current.id && topology.nodes.some((item) => item.id === current.id) && !linked.has(current.id)) {
    reasons.push('isolated');
  }
  reasons.push(...schedulerLinkReasons(current, topology));
  if (current.id && nodeOnBadEdge(current.id, topology, validation)) reasons.push('linkInvalid');
  const unique = [...new Set(reasons)];
  return {
    ready: unique.length === 0,
    reasons: unique,
    reasonKeys: unique.map((code) => `workflowRun.${code}`),
  };
}

export function readinessSummary(graph, factors = DATA_FACTORS) {
  const topology = deserializeGraph(graph);
  const nodes = {};
  topology.nodes.forEach((node) => {
    nodes[node.id] = nodeReadiness(topology, node, factors);
  });
  const list = Object.values(nodes);
  return {
    nodes,
    readyCount: list.filter((item) => item.ready).length,
    notReadyCount: list.filter((item) => !item.ready).length,
    allReady: list.length > 0 && list.every((item) => item.ready),
  };
}
