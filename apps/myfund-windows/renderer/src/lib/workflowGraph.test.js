import test from 'node:test';
import assert from 'node:assert/strict';
import { canAddNode, canConnect, createNode, deserializeGraph, edgeAllowed, factorSymbolKind, isScreenSpecFactor, isUnsupportedFactorWindow, layoutGraph, nodeLabelKey, nodePorts, nodeSummary, normalizeFactorCondition, normalizeOutputData, NODE_TYPES, PALETTE_NODE_TYPES, PORT_TYPES, screenFactorOps, screenFactorUnits, screenFactorValueType, screenUnitLabelKey, serializeGraph, unsupportedWindowReasonKey, validateGraph } from './workflowGraph.js';
import { WORKFLOW_NODE_CONTRACT as CONTRACT } from './workflowContract.js';
import { dictionaries, translate } from './i18n.js';
import { factorWindows, formatFactorWindow, matchesKeyword, searchKeywords } from './keywordSearch.js';
import { DATA_INTERFACES } from '../data/dataInterfaces.js';
import { DATA_FACTORS } from '../data/dataFactors.js';

const node = (id, type = 'prompt', data = {}) => ({ ...createNode(type), id, data: { ...createNode(type).data, ...data } });
const edge = (source, target, id = `${source}-${target}`) => ({ id, source, target });
const codes = (issues) => issues.map((issue) => issue.code);

test('palette includes data_script and hides gate/branch without dropping them from NODE_TYPES', () => {
  assert.deepEqual([...NODE_TYPES], [
    'prompt', 'data_api', 'data_factor', 'data_script', 'gate', 'watch', 'branch', 'output', 'notify', 'product', 'indicator', 'trigger',
  ]);
  assert.deepEqual([...PALETTE_NODE_TYPES], [
    'prompt', 'data_api', 'data_factor', 'data_script', 'watch', 'output', 'notify', 'product', 'indicator', 'trigger',
  ]);
  assert.equal(PALETTE_NODE_TYPES.includes('data_script'), true);
  assert.equal(PALETTE_NODE_TYPES.includes('gate'), false);
  assert.equal(PALETTE_NODE_TYPES.includes('branch'), false);
  const empty = { nodes: [] };
  assert.equal(canAddNode(empty, 'data_script'), true);
  assert.equal(canAddNode(empty, 'gate'), false);
  assert.equal(canAddNode(empty, 'branch'), false);
  for (const type of PALETTE_NODE_TYPES) {
    if (type === 'prompt' || type === 'output') continue;
    assert.equal(canAddNode(empty, type), true, type);
  }
});

test('data_script keeps its label key and uses the localized compute engine label', () => {
  assert.equal(nodeLabelKey('data_script'), 'workflowNode.nodeDataScript');
  assert.equal(translate(nodeLabelKey('data_script'), {}, 'zh'), '计算引擎');
  assert.equal(translate(nodeLabelKey('data_script'), {}, 'en'), 'Compute engine');
});

test('deserializeGraph still restores data_script and gate with their ports', () => {
  const restored = deserializeGraph({
    nodes: [
      { id: 's', type: 'data_script', data: { scriptKey: 'gold_spot', params: { symbol: 'XAU' } } },
      { id: 'g', type: 'gate', data: { field: 'close', op: 'gt', value: 10, onMiss: 'silent' } },
      { id: 'w', type: 'watch', data: { scriptKey: 'gold_spot', intervalSec: 300 } },
    ],
    edges: [{ id: 'e1', source: 's', target: 'g' }],
  });
  assert.deepEqual(restored.nodes.map((item) => item.type), ['data_script', 'gate', 'watch']);
  assert.equal(restored.nodes[0].data.scriptKey, 'gold_spot');
  assert.equal(restored.nodes[1].data.field, 'close');
  assert.equal(restored.nodes[1].data.op, 'gt');
  assert.deepEqual(nodePorts('data_script'), { inputs: ['dataset'], outputs: ['dataset'] });
  assert.deepEqual(nodePorts('gate'), { inputs: ['dataset', 'factor'], outputs: ['dataset', 'text'] });
  assert.deepEqual(nodePorts('watch'), { inputs: ['dataset'], outputs: ['dataset', 'text'] });
  assert.equal(validateGraph(restored).errors.some((issue) => issue.code === 'port_incompatible'), false);
  assert.equal(canConnect({ nodes: [node('a', 'data_script'), node('b', 'gate')] }, 'a', 'b'), true);
  assert.equal(canConnect({ nodes: [node('a', 'watch'), node('b', 'prompt')] }, 'a', 'b'), true);
});

test('watch dailyLimit survives graph parsing and serialization, including legacy and cleared caps', () => {
  for (const [dailyLimit, expected] of [[undefined, 0], ['', 0], [0, 0], ['7', 7], [100, 100], [101, 100]]) {
    const graph = deserializeGraph({ nodes: [node('w', 'watch', { dailyLimit })], edges: [] });
    assert.equal(graph.nodes[0].data.dailyLimit, expected);
    assert.deepEqual(deserializeGraph(serializeGraph(graph)), graph);
  }
});

test('all five factories have independent safe defaults and unique identities', () => {
  const nodes = NODE_TYPES.map((type) => createNode(type, { x: 10, y: 20 }));
  assert.equal(new Set(nodes.map((n) => n.id)).size, NODE_TYPES.length);
  assert.deepEqual(nodes.map((n) => n.type), [...NODE_TYPES]);
  assert.ok(nodes.every((n) => !Object.hasOwn(n.data, 'title') && n.position.x === 10));
  const byType = Object.fromEntries(nodes.map((item) => [item.type, item]));
  assert.equal(byType.prompt.data.text, '');
  assert.deepEqual(byType.data_api.data.params, {});
  assert.equal(byType.data_factor.data.factorKey, '');
  assert.equal(byType.data_script.data.scriptKey, '');
  assert.deepEqual(byType.data_script.data.params, {});
  assert.equal(byType.gate.data.field, '');
  assert.equal(byType.gate.data.onMiss, 'silent');
  assert.equal(byType.watch.data.intervalSec, 300);
  assert.equal(byType.watch.data.cooldownSec, 1800);
  assert.equal(byType.watch.data.action, 'trigger_run');
  assert.equal(byType.watch.data.offHours, false);
  assert.deepEqual(byType.branch.data.cases, []);
  assert.equal(byType.output.data.format, 'markdown');
  assert.equal(byType.notify.data.channel, '');
  assert.equal(createNode('invalid').type, 'prompt');
});

test('legacy titles are removed from every node without mutating the input', () => {
  const input = { nodes: NODE_TYPES.map((type) => node(type, type, { title: 'Old title' })) };
  const result = deserializeGraph(input);
  assert.ok(result.nodes.every((n) => !Object.hasOwn(n.data, 'title')));
  assert.ok(input.nodes.every((n) => n.data.title === 'Old title'));
  assert.deepEqual(deserializeGraph(serializeGraph(result)), result);
});

test('output schema contains only format and supplement with safe defaults', () => {
  assert.deepEqual(createNode('output').data, { format: 'markdown', supplement: '' });
  assert.deepEqual(normalizeOutputData({ artifact_type: 'pdf', format: 'pdf', skeleton: [null, 'A', 2, ''], style: {}, template: [] }), {
    format: 'markdown', supplement: '章节：A',
  });
  for (const format of [undefined, null, '', 'pdf', 'HTML', {}, 42]) {
    assert.equal(normalizeOutputData({ format }).format, 'markdown');
  }
  assert.deepEqual(normalizeOutputData({ format: 'html', supplement: 'Keep this' }), { format: 'html', supplement: 'Keep this' });
});

test('legacy contract migrates verbatim to supplement and stays migrated on reload', () => {
  const contract = '  # Summary\n\nKeep the indentation.\n';
  const graph = deserializeGraph({ nodes: [node('out', 'output', { contract })] });
  assert.deepEqual(graph.nodes[0].data, { format: 'markdown', supplement: contract });
  assert.deepEqual(deserializeGraph(serializeGraph(graph)), graph);
});

test('all legacy output text merges in order without mutation and remains idempotent', () => {
  const data = { format: 'html', artifact_type: 'table', supplement: 'Existing', template: '# Example\n  Indented',
    contract: 'Old requirement', style: 'Plain', skeleton: [' B ', '', null, 'A'] };
  const input = structuredClone(data);
  const expected = { format: 'html', supplement: 'Existing\n# Example\n  Indented\nOld requirement\nPlain\n章节：B → A' };
  assert.deepEqual(normalizeOutputData(data), expected);
  assert.deepEqual(data, input);
  let graph = deserializeGraph({ nodes: [node('out', 'output', data)] });
  for (let i = 0; i < 3; i += 1) {
    graph = deserializeGraph(serializeGraph(graph));
    assert.deepEqual(graph.nodes[0].data, expected);
  }
});

test('mixed templates and object contracts remain readable; empty legacy fields are omitted', () => {
  assert.equal(normalizeOutputData({ template: '# Same', contract: '# Same' }).supplement, '# Same');
  assert.deepEqual(JSON.parse(normalizeOutputData({ contract: { sections: ['A'] } }).supplement), { sections: ['A'] });
  assert.deepEqual(normalizeOutputData({ supplement: '  ', template: '\n', style: '\t', contract: '', skeleton: ['', ' '] }), {
    format: 'markdown', supplement: '',
  });
});

test('node summaries show localized selections and never use old titles or raw keys', () => {
  const t = (key, values) => translate(key, values, 'zh');
  assert.equal(nodeSummary('data_api', { apiKey: DATA_INTERFACES[0].key, title: 'Old' }, t), DATA_INTERFACES[0].labelZh);
  assert.equal(nodeSummary('data_factor', { factorKey: DATA_FACTORS[0].key }, t), DATA_FACTORS[0].labelZh);
  assert.equal(nodeSummary('data_api', { apiKey: 'unknown', title: 'Old' }, t), t('autoEditor.nodeSummaryEmpty'));
  assert.equal(nodeSummary('notify', { channel: 'feishu' }, t), t('workflowNode.notifySummary', {
    channel: t('settings.platform.feishu'), shape: t('workflowNode.notifySummaryShape'),
  }));
  assert.equal(nodeSummary('notify', {}, t), t('autoEditor.nodeSummaryEmpty'));
  assert.equal(nodeSummary('output', { artifact_type: 'table', format: 'html' }, t), 'HTML');
  assert.equal(nodeSummary('output', { supplement: 'Added' }, t), 'Markdown · 已补充');
  assert.equal(nodeSummary('output', { supplement: ' \n' }, t), 'Markdown');
  assert.equal(nodeSummary('prompt', { text: 'a'.repeat(40), title: 'Old' }, t), `${'a'.repeat(32)}…`);
  assert.equal(nodeSummary('prompt', { text: '  Short\ntext  ' }, t), 'Short text');
  const en = (key, values) => translate(key, values, 'en');
  assert.equal(nodeSummary('data_factor', { factorKey: DATA_FACTORS[0].key }, en, 'en'), DATA_FACTORS[0].labelEn);
  assert.equal(nodeSummary('output', { artifact_type: 'table', format: 'html' }, en, 'en'), 'HTML');
  assert.equal(nodeSummary('output', { format: 'html', supplement: 'Added' }, en, 'en'), 'HTML · Supplemented');
  assert.equal(nodeSummary('notify', { channel: 'feishu' }, en, 'en'), en('workflowNode.notifySummary', {
    channel: en('settings.platform.feishu'), shape: en('workflowNode.notifySummaryShape'),
  }));
  assert.equal(nodeSummary('data_script', { scriptKey: 'gold_spot', scriptLabel: '现货金' }, t), '现货金');
  assert.equal(nodeSummary('gate', { field: 'close', op: 'gt', value: 10 }, t), 'close 大于 10');
  assert.equal(nodeSummary('watch', { scriptKey: 'gold_spot', scriptLabel: '现货金', intervalSec: 120, cooldownSec: 600 }, t), '现货金 · 120s / 600s');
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
    assert.ok(codes(validateGraph({ nodes: ['a', 'b', 'c'].map((id) => node(id)), edges }).errors).includes('cycle'));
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
  const graph = { nodes: ['a', 'b', 'c', 'd'].map((id) => node(id, id === 'd' ? 'output' : id === 'a' ? 'data_api' : 'prompt', { text: 'Analyze' })),
    edges: [edge('a', 'b'), edge('a', 'c'), edge('b', 'd'), edge('c', 'd')] };
  const before = structuredClone(graph);
  assert.deepEqual(validateGraph(graph), { errors: [], warnings: [] });
  assert.deepEqual(graph, before);
});

test('port definitions are immutable and unknown types have no ports', () => {
  assert.deepEqual(PORT_TYPES, ['dataset', 'factor', 'text', 'report']);
  assert.deepEqual(nodePorts('unknown'), { inputs: [], outputs: [] });
  assert.deepEqual(nodePorts('data_script'), { inputs: ['dataset'], outputs: ['dataset'] });
  assert.deepEqual(nodePorts('gate'), { inputs: ['dataset', 'factor'], outputs: ['dataset', 'text'] });
  assert.deepEqual(nodePorts('watch'), { inputs: ['dataset'], outputs: ['dataset', 'text'] });
  assert.throws(() => nodePorts('prompt').inputs.push('report'), TypeError);
});

// The 15 pairings the backend `parse_workflow` accepts (contract `accepts_from`). Ports alone
// would also admit the 9 pairs below; canConnect must refuse those so saving never 422s.
const allowedPairs = new Set([
  'product:indicator', 'indicator:trigger', 'trigger:prompt',
  'data_api:prompt', 'data_api:gate', 'data_api:branch',
  'data_factor:prompt', 'data_factor:gate', 'data_factor:branch',
  'data_script:prompt', 'data_script:gate', 'data_script:data_script', 'data_script:branch',
  'gate:prompt', 'gate:notify', 'gate:gate', 'gate:data_script', 'gate:branch',
  'watch:prompt', 'watch:notify', 'watch:data_script', 'watch:branch',
  'branch:prompt',
  'prompt:output', 'prompt:notify', 'output:notify',
]);
const portOnlyPairs = new Set([
  'data_api:watch', 'data_api:data_script',
  'data_script:watch',
  'gate:output', 'gate:watch',
  'watch:output', 'watch:gate', 'watch:watch',
  'branch:output', 'branch:notify', 'branch:data_script', 'branch:gate', 'branch:watch', 'branch:branch',
]);
for (const source of NODE_TYPES) {
  test(`link matrix: ${source} to every node type follows the contract`, () => {
    for (const target of NODE_TYPES) {
      const graph = { nodes: [node('a', source), node('b', target)] };
      assert.equal(canConnect(graph, 'a', 'b'), allowedPairs.has(`${source}:${target}`), `${source} -> ${target}`);
      assert.equal(edgeAllowed(source, target), allowedPairs.has(`${source}:${target}`), `${source} -> ${target}`);
    }
  });
}

test('the contract copy carries exactly the allowed pairs', () => {
  const fromContract = new Set(Object.entries(CONTRACT.node_types)
    .flatMap(([target, spec]) => spec.accepts_from.map((source) => `${source}:${target}`)));
  assert.deepEqual([...fromContract].sort(), [...allowedPairs].sort());
});

test('port-compatible pairs the contract rejects are blocked on connect and flagged on validate', () => {
  for (const pair of portOnlyPairs) {
    const [source, target] = pair.split(':');
    const graph = { nodes: [node('a', source), node('b', target)], edges: [{ id: 'e', source: 'a', target: 'b' }] };
    assert.equal(canConnect({ nodes: graph.nodes }, 'a', 'b'), false, pair);
    const { errors } = validateGraph(graph);
    assert.deepEqual(errors.map((issue) => issue.code), ['edge_not_allowed'], pair);
    assert.equal(errors[0].messageKey, 'autoEditor.linkNotAllowed');
    assert.equal(errors[0].edgeId, 'e');
  }
});

test('exact handle types must match even when the node types are compatible', () => {
  const graph = { nodes: [node('a', 'data_api'), node('b', 'prompt')] };
  assert.equal(canConnect(graph, { source: 'a', target: 'b', sourceHandle: 'dataset', targetHandle: 'dataset' }), true);
  for (const [sourceHandle, targetHandle] of [['dataset', 'factor'], ['text', 'dataset'], ['missing', 'dataset']]) {
    assert.equal(canConnect(graph, { source: 'a', target: 'b', sourceHandle, targetHandle }), false);
  }
});

test('self links, absent nodes and duplicate edges are rejected', () => {
  const graph = { nodes: [node('a', 'data_api'), node('b', 'prompt')], edges: [edge('a', 'b')] };
  for (const [source, target] of [['a', 'a'], ['a', 'missing'], ['missing', 'b'], ['a', 'b']]) assert.equal(canConnect(graph, source, target), false);
});

test('an otherwise compatible edge cannot complete a legacy cycle', () => {
  const graph = { nodes: [node('a', 'data_api'), node('b', 'prompt')], edges: [edge('b', 'a')] };
  assert.equal(canConnect(graph, 'a', 'b'), false);
});

test('legacy endpoint becomes read-only metadata without inventing an api key', () => {
  const graph = deserializeGraph({ nodes: [node('a', 'data_api', { endpoint: '/old/quotes' }), node('b', 'prompt')], edges: [edge('a', 'b')] });
  assert.equal(graph.nodes[0].data.legacyEndpoint, '/old/quotes');
  assert.equal(graph.nodes[0].data.apiKey, '');
  assert.equal('endpoint' in graph.nodes[0].data, false);
  assert.equal(graph.edges[0].sourceHandle, 'dataset');
  assert.equal(graph.edges[0].targetHandle, 'dataset');
  assert.deepEqual(deserializeGraph(serializeGraph(graph)), graph);
});

test('legacy incompatible edges survive with render anchors and scoped errors', () => {
  const graph = deserializeGraph({ nodes: [node('a', 'notify'), node('b', 'data_api')], edges: [edge('a', 'b')] });
  assert.equal(graph.edges.length, 1);
  assert.equal(graph.edges[0].sourceHandle, 'legacy-output');
  assert.equal(graph.edges[0].targetHandle, 'legacy-input');
  // Empty-port sides skip type checks so render anchors do not invent a mismatch.
  assert.equal(validateGraph(graph).errors.some((error) => error.code === 'port_incompatible'), false);
  assert.equal(canConnect({ nodes: [node('a', 'notify'), node('b', 'data_api')] }, 'a', 'b'), false);
});

test('handle-less legacy edges are not type-mismatched when a side has empty ports', () => {
  const emptySide = deserializeGraph({
    nodes: [node('a', 'notify'), node('b', 'prompt', { text: 'Analyze' }), node('c', 'output')],
    edges: [edge('a', 'b'), edge('b', 'c')],
  });
  assert.equal(emptySide.edges[0].sourceHandle, 'legacy-output');
  assert.equal(validateGraph(emptySide).errors.some((error) => error.code === 'port_incompatible'), false);
  const typedMismatch = deserializeGraph({
    nodes: [node('a', 'data_factor'), node('b', 'output')],
    edges: [edge('a', 'b')],
  });
  assert.ok(validateGraph(typedMismatch).errors.some((error) => (
    error.code === 'port_incompatible' && error.edgeId === 'a-b' && error.messageKey === 'autoEditor.linkInvalid'
  )));
});

test('watch to data_script to gate to prompt chain infers dataset handles', () => {
  const graph = deserializeGraph({
    nodes: [
      node('w', 'watch'), node('s', 'data_script'), node('g', 'gate'),
      node('p', 'prompt', { text: 'Analyze' }), node('o', 'output'), node('n', 'notify'),
    ],
    edges: [edge('w', 's'), edge('s', 'g'), edge('g', 'p'), edge('p', 'o'), edge('o', 'n')],
  });
  assert.equal(graph.edges[0].sourceHandle, 'dataset');
  assert.equal(graph.edges[0].targetHandle, 'dataset');
  assert.deepEqual(validateGraph(graph).errors, []);
  assert.equal(canConnect({ nodes: [node('a', 'watch'), node('b', 'data_script')] }, 'a', 'b'), true);
  assert.equal(canConnect({ nodes: [node('a', 'gate'), node('b', 'prompt')] }, 'a', 'b'), true);
  assert.equal(canConnect({ nodes: [node('a', 'watch'), node('b', 'prompt')] }, 'a', 'b'), true);
  assert.equal(canConnect({ nodes: [node('a', 'gate'), node('b', 'notify')] }, 'a', 'b'), true);
  assert.equal(canConnect({ nodes: [node('a', 'watch'), node('b', 'notify')] }, 'a', 'b'), true);
});

test('selected catalog labels, exact handles and window strings round trip', () => {
  const graph = deserializeGraph({ nodes: [node('a', 'data_factor', { factorKey: 'pe_ttm', factorLabel: '市盈率', factorLabelEn: 'PE', window: 'ttm' }),
    node('b', 'prompt'), node('c', 'data_api', { apiKey: 'quote', apiLabel: '行情', apiLabelEn: 'Quote' })],
  edges: [{ ...edge('a', 'b'), sourceHandle: 'factor', targetHandle: 'factor' }] });
  assert.deepEqual(deserializeGraph(serializeGraph(graph)), graph);
  assert.equal(graph.nodes[0].data.window, 'ttm');
  assert.equal(graph.nodes[2].data.apiLabelEn, 'Quote');
});

test('selected API path is derived from the real catalog and survives the existing save serializer', async () => {
  const { assembleWorkflowPrompt } = await import('./automationCreatePayload.js');
  const api = DATA_INTERFACES[0];
  const graph = deserializeGraph({ nodes: [node('a', 'data_api', { apiKey: api.key, endpoint: '/untrusted/manual/path' })] });
  assert.equal(graph.nodes[0].data.endpoint, api.path);
  assert.equal(graph.nodes[0].data.apiLabel, api.labelZh);
  assert.equal(graph.nodes[0].data.legacyEndpoint, undefined);
  assert.ok(assembleWorkflowPrompt(graph).includes(`endpoint=${api.path}`));
  assert.deepEqual(deserializeGraph(serializeGraph(graph)), graph);
});

test('catalogued POST endpoints persist method so the backend does not call them as GET', () => {
  const post = DATA_INTERFACES.find((item) => item.method === 'POST');
  const get = DATA_INTERFACES.find((item) => item.method === 'GET');
  const graph = deserializeGraph({ nodes: [
    node('a', 'data_api', { apiKey: post.key }),
    node('b', 'data_api', { apiKey: get.key, method: 'POST' }),
    node('c', 'data_api', { apiKey: '', legacyEndpoint: '/api/v1/screen/execute', method: 'post' }),
  ] });
  assert.equal(graph.nodes[0].data.method, 'POST');
  // The catalog wins over a stale stored verb; GET stays implicit so existing graphs are unchanged.
  assert.equal(Object.hasOwn(graph.nodes[1].data, 'method'), false);
  assert.equal(graph.nodes[2].data.method, 'POST');
  assert.deepEqual(deserializeGraph(serializeGraph(graph)), graph);
});

test('rsi is screenable in the frontend exactly as the backend predicate registry declares', () => {
  const rsi = DATA_FACTORS.find((item) => item.key === 'rsi');
  assert.equal(isScreenSpecFactor(rsi), true);
  assert.deepEqual(screenFactorOps(rsi), ['gt', 'gte', 'lt', 'lte', 'eq', 'ne', 'between']);
  assert.deepEqual(screenFactorUnits(rsi), ['score']);
  assert.equal(rsi.window, '14d');
  assert.equal(DATA_FACTORS.filter((item) => item.key === 'rsi').length, 1);
});

test('malformed legacy endpoint and handles normalize without throwing', () => {
  const graph = deserializeGraph({ nodes: [node('a', 'data_api', { endpoint: {}, apiKey: [] }), node('b', 'prompt')],
    edges: [{ ...edge('a', 'b'), sourceHandle: {}, targetHandle: [] }] });
  assert.equal(graph.nodes[0].data.legacyEndpoint, undefined);
  assert.equal(graph.nodes[0].data.apiKey, '');
  assert.equal(graph.edges[0].targetHandle, 'dataset');
});

const searchable = { key: 'quote_daily', labelZh: '每日行情', labelEn: 'Daily Quote', keywords: ['股票', 'Market Price'] };
test('keyword search matches Chinese labels and keywords', () => {
  assert.equal(matchesKeyword(searchable, '行情'), true);
  assert.equal(matchesKeyword(searchable, '股票'), true);
});
test('keyword search matches English labels and keywords', () => {
  assert.equal(matchesKeyword(searchable, 'quote'), true);
  assert.equal(matchesKeyword(searchable, 'Market Price'), true);
});
test('keyword search ignores case and matches keys', () => assert.equal(matchesKeyword(searchable, 'QUOTE_DAILY'), true));
test('keyword search supports mixed Chinese and English terms', () => {
  assert.equal(matchesKeyword(searchable, '行情 QUOTE 股票'), true);
  assert.equal(matchesKeyword(searchable, '行情 missing'), false);
});
test('empty search returns the first twenty catalog entries', () => {
  assert.deepEqual(searchKeywords(DATA_INTERFACES, '  '), DATA_INTERFACES.slice(0, 20));
});
test('unmatched search returns no results', () => assert.deepEqual(searchKeywords([searchable], 'nonexistent'), []));
test('search safely accepts missing optional catalog fields', () => {
  assert.equal(matchesKeyword({ key: 'rsi' }, 'RSI'), true);
  assert.deepEqual(searchKeywords(null, 'a'), []);
});
test('real interface and factor catalogs are searchable bilingually', () => {
  for (const query of ['行情', 'quote']) assert.ok(searchKeywords(DATA_INTERFACES, query).length > 0);
  for (const query of ['动量', 'momentum']) assert.ok(searchKeywords(DATA_FACTORS, query).length > 0);
});
test('factor window choices split catalog alternatives and preserve numeric legacy values', () => {
  assert.deepEqual(factorWindows({ window: '20d/60d/120d' }), ['20d', '60d', '120d']);
  assert.deepEqual(factorWindows({ window: [5, 10, 5] }), ['5', '10']);
  assert.deepEqual(factorWindows({}), []);
  assert.equal(deserializeGraph({ nodes: [node('a', 'data_factor', { window: 14 })] }).nodes[0].data.window, 14);
});

test('formatFactorWindow localizes Nd/Ny/words/combos and falls back', () => {
  assert.equal(formatFactorWindow('14d', 'zh'), '14 天');
  assert.equal(formatFactorWindow('14d', 'en'), '14d');
  assert.equal(formatFactorWindow('3y', 'zh'), '3 年');
  assert.equal(formatFactorWindow('3y', 'en'), '3y');
  assert.equal(formatFactorWindow('daily', 'zh'), '每日');
  assert.equal(formatFactorWindow('daily', 'en'), 'Daily');
  assert.equal(formatFactorWindow('weekly', 'zh'), '每周');
  assert.equal(formatFactorWindow('weekly', 'en'), 'Weekly');
  assert.equal(formatFactorWindow('quarterly', 'zh'), '季度');
  assert.equal(formatFactorWindow('quarterly', 'en'), 'Quarterly');
  assert.equal(formatFactorWindow('ttm', 'zh'), '滚动一年');
  assert.equal(formatFactorWindow('ttm', 'en'), 'TTM');
  assert.equal(formatFactorWindow('latest_quarter', 'zh'), '最新季度');
  assert.equal(formatFactorWindow('latest_quarter', 'en'), 'Latest quarter');
  assert.equal(formatFactorWindow('realtime', 'zh'), '实时');
  assert.equal(formatFactorWindow('realtime', 'en'), 'Real-time');
  assert.equal(formatFactorWindow('14d/daily', 'zh'), '14 天 / 每日');
  assert.equal(formatFactorWindow('14d/daily', 'en'), '14d / Daily');
  assert.equal(formatFactorWindow('latest_quarter/ttm', 'zh'), '最新季度 / 滚动一年');
  assert.equal(formatFactorWindow('20d/60d/3y', 'en'), '20d / 60d / 3y');
  assert.equal(formatFactorWindow('weird', 'zh'), 'weird');
  assert.equal(formatFactorWindow('weird', 'en'), 'weird');
  assert.equal(formatFactorWindow('14d/unknown', 'zh'), '14 天 / unknown');
  assert.equal(formatFactorWindow(null, 'zh'), '');
});

test('data_factor condition is normalized and invalid payloads are dropped', () => {
  const graph = deserializeGraph({
    nodes: [node('a', 'data_factor', { factorKey: 'volume_ratio', condition: { op: 'gt', value: '2.5', sort: 'desc' } })],
  });
  assert.deepEqual(graph.nodes[0].data.condition, { op: 'gt', value: 2.5, sort: 'desc' });
  assert.deepEqual(deserializeGraph(serializeGraph(graph)).nodes[0].data.condition, { op: 'gt', value: 2.5, sort: 'desc' });
  assert.equal(deserializeGraph({ nodes: [node('a', 'data_factor', { condition: { op: 'gt' } })] }).nodes[0].data.condition, undefined);
  assert.equal(deserializeGraph({ nodes: [node('a', 'data_factor', { condition: { op: 'between', value: 1 } })] }).nodes[0].data.condition, undefined);
  assert.equal(deserializeGraph({ nodes: [node('a', 'data_factor', { condition: { op: 'gt', value: 'x' } })] }).nodes[0].data.condition, undefined);
  assert.equal(deserializeGraph({ nodes: [node('a', 'data_factor', { condition: 'gt' })] }).nodes[0].data.condition, undefined);
  assert.deepEqual(normalizeFactorCondition({ op: 'lte', value: 0 }), { op: 'lte', value: 0 });
  assert.deepEqual(normalizeFactorCondition({ op: 'eq', value: true }), { op: 'eq', value: true });
  assert.deepEqual(normalizeFactorCondition({ op: 'eq', value: 'pre_increase' }), { op: 'eq', value: 'pre_increase' });
});

test('data_factor between condition serializes as [a, b] and drops illegal pairs', () => {
  const graph = deserializeGraph({
    nodes: [node('a', 'data_factor', { factorKey: 'volume_ratio', condition: { op: 'between', value: ['1.2', '3'] } })],
  });
  assert.deepEqual(graph.nodes[0].data.condition, { op: 'between', value: [1.2, 3] });
  assert.deepEqual(deserializeGraph(serializeGraph(graph)).nodes[0].data.condition, { op: 'between', value: [1.2, 3] });
  assert.equal(normalizeFactorCondition({ op: 'between', value: [1] }), undefined);
  assert.equal(normalizeFactorCondition({ op: 'between', value: [1, 'x'] }), undefined);
  assert.equal(normalizeFactorCondition({ op: 'between', value: [Number.NaN, 2] }), undefined);
  assert.equal(normalizeFactorCondition({ op: 'between', value: { min: 1, max: 2 } }), undefined);
  assert.deepEqual(normalizeFactorCondition({ op: 'between', value: [0, -1.5], sort: 'asc' }), { op: 'between', value: [0, -1.5], sort: 'asc' });
});

test('workflowNode condition i18n keys stay paired', () => {
  const keys = Object.keys(dictionaries.zh).filter((key) => key.startsWith('workflowNode.'));
  assert.ok(keys.includes('workflowNode.fieldCondition'));
  keys.forEach((key) => {
    assert.equal(typeof dictionaries.en[key], 'string', key);
    assert.ok(dictionaries.zh[key].trim(), key);
    assert.ok(dictionaries.en[key].trim(), key);
  });
  assert.equal(dictionaries.zh['autoEditor.windowLabel'], '计算周期（可选）');
  assert.equal(dictionaries.en['autoEditor.windowLabel'], 'Calculation period (optional)');
  assert.equal(dictionaries.zh['autoEditor.fieldWindow'], '计算周期');
  assert.equal(dictionaries.en['autoEditor.fieldWindow'], 'Calculation period');
  assert.equal(dictionaries.zh['workflowNode.unsupportedWindow'], '该周期 fin-data 当前不支持');
  assert.equal(dictionaries.en['workflowNode.unsupportedWindow'], 'This period is not currently supported by fin-data');
});

test('screen_spec factors expose ops metadata and hide condition for insight fields', () => {
  const volume = DATA_FACTORS.find((item) => item.key === 'volume_ratio' && String(item.source || '').startsWith('screen_spec/'));
  const insight = DATA_FACTORS.find((item) => item.key === 'earnings_to_price');
  assert.ok(volume);
  assert.equal(isScreenSpecFactor(volume), true);
  assert.equal(isScreenSpecFactor(insight), false);
  assert.ok(screenFactorOps(volume).includes('gt'));
  assert.ok(screenFactorOps(volume).includes('between'));
  assert.ok(Array.isArray(volume.ops) && volume.ops.includes('gt'));
  assert.ok(Array.isArray(volume.units) && volume.units.includes('ratio'));
  assert.equal(screenFactorValueType(volume), 'number');
  assert.deepEqual(screenFactorUnits(volume), ['ratio']);
  assert.equal(screenUnitLabelKey('ratio'), 'workflowNode.unitRatio');
  assert.equal(screenUnitLabelKey('percent'), 'workflowNode.unitPercent');
  assert.equal(screenUnitLabelKey('unknown'), '');
});

test('factor symbol kind switches by catalog source and key prefix', () => {
  const gold = DATA_FACTORS.find((item) => item.key === 'gold_etf_entry');
  const silver = DATA_FACTORS.find((item) => item.key === 'silver_etf_flow');
  const market = DATA_FACTORS.find((item) => item.key === 'mkt_limit_up_cnt');
  const rsi = DATA_FACTORS.find((item) => item.key === 'rsi');
  const volume = DATA_FACTORS.find((item) => item.key === 'volume_ratio' && String(item.source || '').startsWith('screen_spec/'));
  assert.equal(factorSymbolKind(gold), 'metal');
  assert.equal(factorSymbolKind(silver), 'metal');
  assert.equal(factorSymbolKind(market), 'market');
  assert.equal(factorSymbolKind(rsi), 'security');
  assert.equal(factorSymbolKind(volume), 'security');
  assert.equal(factorSymbolKind({ source: 'factor_catalog/local', unit: 'Commodity', keywords: ['黄金'] }), 'metal');
});

test('unsupported screen windows are marked from vocab metadata', () => {
  const drawdown = DATA_FACTORS.find((item) => item.key === 'drawdown' && String(item.source || '').startsWith('screen_spec/'));
  const fcf = DATA_FACTORS.find((item) => item.key === 'free_cash_flow');
  const roe = DATA_FACTORS.find((item) => item.key === 'roe' && String(item.source || '').startsWith('screen_spec/'));
  const bullish = DATA_FACTORS.find((item) => item.key === 'is_multi_ma_bullish' && String(item.source || '').startsWith('screen_spec/'));
  assert.equal(isUnsupportedFactorWindow(drawdown, '3y'), true);
  assert.equal(isUnsupportedFactorWindow(drawdown, '5y'), true);
  assert.equal(isUnsupportedFactorWindow(drawdown, '250d'), false);
  assert.equal(isUnsupportedFactorWindow(fcf, 'ttm'), true);
  assert.equal(fcf.supported, false);
  assert.equal(isUnsupportedFactorWindow(roe, 'ttm'), true);
  assert.equal(isUnsupportedFactorWindow(roe, 'latest_quarter'), false);
  assert.equal(unsupportedWindowReasonKey(drawdown), 'workflowNode.unsupportedDrawdownLong');
  assert.equal(unsupportedWindowReasonKey(fcf), 'workflowNode.unsupportedFreeCashFlow');
  assert.equal(screenFactorValueType(bullish), 'boolean');
  assert.equal(screenFactorValueType({ enumOptions: [{ value: 'a' }] }), 'enum');
  assert.ok(Array.isArray(bullish.enumOptions) && bullish.enumOptions.length === 2);
});

test('data_factor symbol is trimmed and round-tripped as a raw string', () => {
  const graph = deserializeGraph({
    nodes: [node('a', 'data_factor', { factorKey: 'rsi', symbol: '  600519.SH  ' })],
  });
  assert.equal(graph.nodes[0].data.symbol, '600519.SH');
  assert.deepEqual(deserializeGraph(serializeGraph(graph)).nodes[0].data.symbol, '600519.SH');
  assert.equal(deserializeGraph({ nodes: [node('a', 'data_factor', { symbol: '   ' })] }).nodes[0].data.symbol, undefined);
  assert.equal(deserializeGraph({ nodes: [node('a', 'data_factor', { symbol: 600519 })] }).nodes[0].data.symbol, undefined);
});

test('scheduler node data round-trips without inline script fields', () => {
  const graph = deserializeGraph({
    nodes: [
      node('s', 'data_script', { scriptKey: 'gold_spot', params: { symbol: 'XAU' }, timeoutSec: 15, note: 'spot' }),
      node('g', 'gate', { field: 'close', op: 'gte', value: 100, onMiss: 'notify' }),
      node('w', 'watch', { scriptKey: 'gold_spot', intervalSec: 90, field: 'close', op: 'gt', value: 1, action: 'notify_only', offHours: true }),
    ],
    edges: [edge('s', 'g'), edge('g', 'w')],
  });
  assert.equal(graph.nodes[0].data.scriptKey, 'gold_spot');
  assert.equal(graph.nodes[1].data.onMiss, 'silent');
  assert.equal(graph.nodes[2].data.intervalSec, 90);
  assert.equal(graph.nodes[2].data.action, 'notify_only');
  assert.equal(graph.nodes[2].data.offHours, true);
  assert.deepEqual(deserializeGraph(serializeGraph(graph)), graph);
  assert.equal(canConnect({ nodes: [node('a', 'data_script'), node('b', 'gate')] }, 'a', 'b'), true);
  assert.equal(canConnect({ nodes: [node('a', 'gate'), node('b', 'prompt')] }, 'a', 'b'), true);
  assert.equal(canConnect({ nodes: [node('a', 'watch'), node('b', 'notify')] }, 'a', 'b'), true);
  assert.equal(canConnect({ nodes: [node('a', 'watch'), node('b', 'data_script')] }, 'a', 'b'), true);
  assert.equal(canConnect({ nodes: [node('a', 'gate'), node('b', 'notify')] }, 'a', 'b'), true);
  assert.equal(canConnect({ nodes: [node('a', 'watch'), node('b', 'prompt')] }, 'a', 'b'), true);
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

test('branch stays hidden, restores cases, and can fan out to two prompts', () => {
  assert.equal(CONTRACT.node_types.branch.category, 'harness');
  assert.equal(CONTRACT.node_types.branch.palette, false);
  assert.equal(CONTRACT.sentinel.types.includes('branch'), false);
  assert.equal(nodeLabelKey('branch'), 'workflowNode.nodeBranch');
  assert.equal(translate(nodeLabelKey('branch'), {}, 'zh'), '分支');
  assert.equal(translate(nodeLabelKey('branch'), {}, 'en'), 'Branch');
  assert.deepEqual(nodePorts('branch'), { inputs: ['dataset', 'factor'], outputs: ['dataset', 'text'] });
  const restored = deserializeGraph({
    graph_schema_version: 2,
    inputs: { symbol: { required: true, value: '600519.SH' } },
    nodes: [
      { id: 'b', type: 'branch', data: { cases: [
        { when: { trigger: 'watch' }, target: 'pw' },
        { when: { default: true }, target: 'ps' },
      ] } },
      { id: 'pw', type: 'prompt', data: { text: 'watch path' } },
      { id: 'ps', type: 'prompt', data: { template: '分析 {{vars.symbol}}' } },
    ],
    edges: [edge('b', 'pw'), edge('b', 'ps')],
  });
  assert.equal(restored.graph_schema_version, 2);
  assert.equal(restored.inputs.symbol.value, '600519.SH');
  assert.equal(restored.nodes[0].data.cases.length, 2);
  assert.equal(restored.nodes[2].data.template, '分析 {{vars.symbol}}');
  assert.deepEqual(deserializeGraph(serializeGraph(restored)), restored);
  assert.equal(canConnect({ nodes: [node('a', 'watch'), node('b', 'branch')] }, 'a', 'b'), true);
  assert.equal(canConnect({ nodes: [node('a', 'data_factor'), node('b', 'gate')] }, 'a', 'b'), true);
  assert.equal(canConnect({ nodes: [node('a', 'data_api'), node('b', 'gate')] }, 'a', 'b'), true);
  const twoPrompts = { nodes: [node('b', 'branch'), node('p1', 'prompt'), node('p2', 'prompt')] };
  assert.equal(canConnect(twoPrompts, 'b', 'p1'), true);
  assert.equal(canConnect({ ...twoPrompts, edges: [edge('b', 'p1')] }, 'b', 'p2'), true);
});

test('output schema and prompt template survive round trip', () => {
  const graph = deserializeGraph({
    nodes: [
      node('p', 'prompt', { template: '基于 {{materials.a.rendered}}', text: '' }),
      node('o', 'output', { format: 'markdown', schema: { type: 'object', required: ['title'] } }),
    ],
  });
  assert.equal(graph.nodes[0].data.template, '基于 {{materials.a.rendered}}');
  assert.deepEqual(graph.nodes[1].data.schema, { type: 'object', required: ['title'] });
  assert.deepEqual(deserializeGraph(serializeGraph(graph)), graph);
  assert.equal(validateGraph(graph).warnings.some((issue) => issue.code === 'prompt_empty'), false);
});
