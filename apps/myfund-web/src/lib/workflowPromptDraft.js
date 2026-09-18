import { DISPLAY_NODE_TYPES, displayDataValid } from './workflowSimpleChain.js';

/** Traverse incoming edges only; never silently select one of several products. */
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
  const context = {};
  for (let i = 0; i < queue.length; i += 1) {
    const id = queue[i];
    if (id === nodeId) return null;
    if (seen.has(id)) continue;
    seen.add(id);
    const node = nodes.get(id);
    if (!node) return null;
    if (DISPLAY_NODE_TYPES.includes(node.type)) {
      if (context[node.type] || !displayDataValid(node.type, node.data || {})) return null;
      context[node.type] = { ...node.data };
    }
    queue.push(...(parents.get(id) || []));
  }
  return Object.keys(context).length ? context : null;
}

export const confirmPromptOverwrite = (message) => globalThis.confirm(message);

export async function requestPromptDraft(payload) {
  const { api } = await import('../api/client.js');
  return api.post('/automations/prompt-draft', payload, { timeoutMs: 35000 });
}
