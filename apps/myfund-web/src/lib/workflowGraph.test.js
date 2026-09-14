import test from 'node:test';
import assert from 'node:assert/strict';
import { createNode, deserializeGraph, layoutGraph, NODE_TYPES, serializeGraph, validateGraph } from './workflowGraph.js';

const node = (id, type = 'prompt', data = {}) => ({ ...createNode(type), id, data: { ...createNode(type).data, ...data } });
const edge = (source, target, id = `${source}-${target}`) => ({ id, source, target });
const codes = (issues) => issues.map((issue) => issue.code);

test('all five factories have independent safe defaults and unique identities', () => {
  const nodes = NODE_TYPES.map((type) => createNode(type, { x: 10, y: 20 }));
  assert.equal(new Set(nodes.map((n) => n.id)).size, 5);
  assert.deepEqual(nodes.map((n) => n.type), [...NODE_TYPES]);
  assert.ok(nodes.every((n) => n.data.title === '' && n.position.x === 10));
  assert.equal(nodes[0].data.text, '');
  assert.deepEqual(nodes[1].data.params, {});
  assert.equal(nodes[2].data.factorKey, '');
  assert.equal(nodes[3].data.format, 'markdown');
  assert.equal(nodes[4].data.channel, '');
  assert.equal(createNode('invalid').type, 'prompt');
});

test('serialization round trips every node data shape without UI fields', () => {
  const nodes = [node('a', 'prompt', { text: 'Analyze', templateId: 'daily', variables: ['symbol', { key: 'days' }] }),
    node('b', 'data_api', { endpoint: '/quote/batch', params: { symbols: ['A'], nested: { n: 1 } } }),
    node('c', 'data_factor', { factorKey: 'rsi', window: 14 }),
    node('d', 'output', { format: 'html', contract: { sections: ['summary'] } }),
    node('e', 'notify', { channel: 'email' })];
  const graph = deserializeGraph({ nodes, edges: [edge('a', 'b')] });
  const serialized = serializeGraph({ ...graph, selected: true, nodes: graph.nodes.map((n) => ({ ...n, selected: true, measured: { width: 9 } })) });
  assert.deepEqual(deserializeGraph(serialized), graph);
  assert.equal(serialized.includes('selected'), false);
});

test('invalid JSON and absent legacy fields normalize without throwing', () => {
  for (const input of [undefined, null, '', '{', [], 3, true, { nodes: 'bad', edges: null }]) {
    assert.deepEqual(deserializeGraph(input), { version: 1, mode: 'workflow', nodes: [], edges: [] });
    assert.doesNotThrow(() => serializeGraph(input));
  }
  const legacy = deserializeGraph({ graph: { nodes: [{ id: 'old', kind: 'prompt', config: { text: 'old text' } }] } });
  assert.equal(legacy.nodes[0].data.text, 'old text');
});

test('unknown types, malformed data, positions and enums receive safe defaults', () => {
  const graph = deserializeGraph({ nodes: [null, { type: 'bad', position: { x: Infinity, y: '7' }, data: { text: [] } },
    { type: 'output', data: { format: 'pdf' } }, { type: 'data_api', data: { params: [] } },
    { type: 'data_factor', data: { window: -5 } }, { type: 'notify', data: { channel: 'sms' } }] });
  assert.equal(graph.nodes[0].type, 'prompt');
  assert.deepEqual(graph.nodes[0].position, { x: 0, y: 0 });
  assert.equal(graph.nodes[0].data.text, '');
  assert.equal(graph.nodes[1].data.format, 'markdown');
  assert.deepEqual(graph.nodes[2].data.params, {});
  assert.equal(graph.nodes[3].data.window, undefined);
  assert.equal(graph.nodes[4].data.channel, '');
});

test('duplicate identities are repaired and dangling/duplicate edges removed', () => {
  const graph = deserializeGraph({ nodes: [node('a'), node('a'), node('b')],
    edges: [edge('a', 'b', 'x'), edge('a', 'b'), edge('a', 'a-1', 'x'), edge('missing', 'b')] });
  assert.equal(new Set(graph.nodes.map((n) => n.id)).size, 3);
  assert.equal(graph.edges.length, 2);
  assert.equal(new Set(graph.edges.map((e) => e.id)).size, 2);
});

test('circular payloads and unsupported JSON values remain serializable', () => {
  const params = { number: Infinity, bigint: 1n };
  params.self = params;
  const graph = deserializeGraph({ nodes: [node('a', 'data_api', { params })] });
  assert.deepEqual(graph.nodes[0].data.params, { number: null, bigint: null, self: null });
  assert.doesNotThrow(() => serializeGraph(graph));
});

test('an empty graph is an error', () => {
  assert.deepEqual(codes(validateGraph({}).errors), ['empty']);
});

test('cycles, disconnected cycles, and self-loops are errors', () => {
  for (const edges of [[edge('a', 'a')], [edge('a', 'b'), edge('b', 'c'), edge('c', 'a')], [edge('b', 'c'), edge('c', 'b')]]) {
    assert.deepEqual(codes(validateGraph({ nodes: ['a', 'b', 'c'].map((id) => node(id)), edges }).errors), ['cycle']);
  }
});

test('isolated nodes and empty prompts have node-scoped warnings', () => {
  const { warnings } = validateGraph({ nodes: [node('a', 'prompt', { text: '  ' }), node('b', 'output')] });
  assert.equal(warnings.filter((w) => w.code === 'isolated').length, 2);
  assert.equal(warnings.find((w) => w.code === 'prompt_empty').nodeId, 'a');
});

test('terminal output/notify required, an intermediate output is insufficient', () => {
  const graph = { nodes: [node('a', 'output'), node('b', 'data_api')], edges: [edge('a', 'b')] };
  assert.ok(codes(validateGraph(graph).warnings).includes('no_output'));
  for (const type of ['output', 'notify']) {
    const valid = { nodes: [node('a', 'prompt', { text: 'Analyze' }), node('b', type)], edges: [edge('a', 'b')] };
    assert.deepEqual(validateGraph(valid), { errors: [], warnings: [] });
  }
});

test('diamond DAG is valid and validation is nonmutating', () => {
  const graph = { nodes: ['a', 'b', 'c', 'd'].map((id) => node(id, id === 'd' ? 'output' : 'data_api')),
    edges: [edge('a', 'b'), edge('a', 'c'), edge('b', 'd'), edge('c', 'd')] };
  const before = structuredClone(graph);
  assert.deepEqual(validateGraph(graph), { errors: [], warnings: [] });
  assert.deepEqual(graph, before);
});

test('layout is deterministic, finite, left-to-right, and preserves input', () => {
  const graph = { nodes: [node('a'), node('b', 'output')], edges: [edge('a', 'b')] };
  const before = structuredClone(graph);
  const next = layoutGraph(graph);
  assert.ok(next.nodes[1].position.x > next.nodes[0].position.x);
  assert.ok(next.nodes.every((n) => Number.isFinite(n.position.x) && Number.isFinite(n.position.y)));
  assert.deepEqual(next, layoutGraph(graph));
  assert.deepEqual(graph, before);
  assert.deepEqual(layoutGraph(null).nodes, []);
});
