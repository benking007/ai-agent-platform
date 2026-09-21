import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { INDICATOR_FIELDS, INDICATOR_GROUPS, displayDataValid, indicatorOps, indicatorSelection, indicatorSummary } from './workflowSimpleChain.js';
import { createNode, serializeGraph, deserializeGraph, canConnect, nodeSummary, PALETTE_NODE_TYPES } from './workflowGraph.js';
import { nodeReadiness } from './workflowReadiness.js';
import { normalizeWatchData } from './workflowScheduler.js';
import { dictionaries, translate } from './i18n.js';

test('all 39 indicators are generated from tech_snapshot outputs in six groups', () => {
  const metadata = JSON.parse(readFileSync(new URL('../../../../services/myfund/templates/task_scripts/tech_snapshot.json', import.meta.url)));
  assert.equal(INDICATOR_FIELDS.length, 39);
  assert.deepEqual(INDICATOR_FIELDS.map(({ group, ...field }) => field), metadata.outputs);
  assert.deepEqual(new Set(INDICATOR_FIELDS.map((field) => field.group)), new Set(INDICATOR_GROUPS));
  for (const field of INDICATOR_FIELDS) {
    assert.ok(field.label && field.labelEn);
    assert.ok(displayDataValid('indicator', { field: field.path, op: 'eq', value: field.example }));
    if (field.role === 'state') assert.deepEqual(indicatorOps(field), ['eq', 'ne']);
  }
});

test('display nodes remain display nodes through persistence, with contract-driven connections', () => {
  const types = ['product', 'indicator', 'trigger', 'prompt', 'output'];
  const nodes = types.map((type) => createNode(type));
  nodes[0].data.symbol = '600519.SH';
  nodes[1].data = { field: 'last', op: 'between', value: 1200, value2: 1400 };
  const edges = nodes.slice(1).map((node, index) => ({ id: `e${index}`, source: nodes[index].id, target: node.id }));
  const graph = { nodes, edges };
  const saved = deserializeGraph(serializeGraph(graph));
  assert.deepEqual(saved.nodes.map((node) => node.type), types);
  assert.deepEqual(saved.nodes[1].data, nodes[1].data);
  for (const node of nodes.slice(0, 3)) {
    assert.ok(PALETTE_NODE_TYPES.includes(node.type));
    assert.equal(nodeReadiness(graph, node).ready, true);
  }
  assert.equal(canConnect({ nodes }, nodes[0].id, nodes[1].id), true);
  assert.equal(canConnect({ nodes }, nodes[0].id, nodes[3].id), false);
  assert.equal(canConnect({ nodes }, nodes[2].id, nodes[4].id), false);
  assert.equal(nodeReadiness({ nodes, edges: [] }, nodes[1]).ready, false);
});

test('numeric ranges, enums and trigger limits reject incomplete or invalid configurations', () => {
  const range = { field: 'last', op: 'between', value: 10, value2: 20 };
  for (const patch of [{ value: '' }, { value2: undefined }, { value2: 9 }, { value: true }, { value2: Infinity }, { field: 'unknown' }]) {
    assert.equal(displayDataValid('indicator', { ...range, ...patch }), false);
  }
  assert.ok(displayDataValid('indicator', { ...range, op: 'not_between', value2: 10 }));
  const state = indicatorSelection('ma_align');
  assert.ok(displayDataValid('indicator', state));
  assert.equal(displayDataValid('indicator', { ...state, value: 'invalid' }), false);
  assert.equal(displayDataValid('indicator', { ...state, op: 'gt' }), false);
  const trigger = createNode('trigger').data;
  for (const patch of [{ intervalSec: 59 }, { intervalSec: 60.5 }, { dailyLimit: 101 }, { dailyLimit: -1 }, { offHours: 1 }, { cooldownSec: -1 }]) {
    assert.equal(displayDataValid('trigger', { ...trigger, ...patch }), false);
  }
  assert.ok(displayDataValid('trigger', { ...trigger, dailyLimit: 0, cooldownSec: 0 }));
  assert.equal(normalizeWatchData({ ...range }).value2, 20);
});

test('new labels and summaries are bilingual and show readable names instead of paths', () => {
  const keys = Object.keys(dictionaries.zh).filter((key) => key.startsWith('flow.'));
  assert.ok(keys.length > 30);
  for (const key of keys) assert.ok(dictionaries.en[key], key);
  assert.equal(dictionaries.zh['flow.indicator.group.metal'], '金银');
  assert.equal(dictionaries.en['flow.indicator.group.metal'], 'Gold & Silver');
  for (const language of ['zh', 'en']) {
    const t = (key, vars) => translate(key, vars, language);
    const summary = indicatorSummary({ field: 'last', op: 'gte', value: 1300 }, t, language);
    assert.match(summary, /≥ 1300/);
    assert.doesNotMatch(summary, /flow\.|\blast\b/);
    const state = nodeSummary('indicator', { field: 'ma_align', op: 'eq', value: 'bull' }, t, language);
    assert.doesNotMatch(state, /ma_align/);
    assert.match(nodeSummary('trigger', { intervalSec: 60, dailyLimit: 0 }, t, language), /60/);
  }
});

test('metal and stock indicator groups are always merged; metal product keeps metal first', async () => {
  const { METAL_INDICATOR_FIELDS, INDICATOR_FIELDS, indicatorFieldsForNode, reconcileProductIndicators } = await import('./workflowSimpleChain.js');
  const metadata = JSON.parse(readFileSync(new URL('../../../../services/myfund/templates/task_scripts/metals_snapshot.json', import.meta.url)));
  assert.deepEqual(METAL_INDICATOR_FIELDS.map((f) => f.path), metadata.outputs.filter((f) => f.role !== 'meta').map((f) => f.path));
  const mergedCount = INDICATOR_FIELDS.length + METAL_INDICATOR_FIELDS.length;
  for (const symbol of ['XAUUSD', 'XAGUSD']) {
    let graph = { nodes: [{ id: 'p', type: 'product', data: { symbol } }, { id: 'i', type: 'indicator', data: { field: 'last', op: 'gte', value: 1 } }], edges: [{ source: 'p', target: 'i' }] };
    graph = reconcileProductIndicators(graph);
    assert.equal(graph.nodes[1].data.field, 'xau_usd');
    const metalFields = indicatorFieldsForNode(graph.nodes[1], graph);
    assert.equal(metalFields.length, mergedCount);
    assert.deepEqual(metalFields.slice(0, METAL_INDICATOR_FIELDS.length).map((f) => f.group), METAL_INDICATOR_FIELDS.map(() => 'metal'));
    assert.ok(metalFields.every((f) => f.label && f.labelEn));
    graph.nodes[1].data = { field: 'gsr', op: 'gte', value: 40 };
    assert.deepEqual(reconcileProductIndicators(graph), graph);
    graph.nodes[0].data.symbol = '600519.SH';
    graph = reconcileProductIndicators(graph);
    assert.equal(graph.nodes[1].data.field, 'gsr');
    const stockFields = indicatorFieldsForNode(graph.nodes[1], graph);
    assert.equal(stockFields.length, mergedCount);
    assert.equal(stockFields[0].group, 'price');
    assert.ok(stockFields.some((f) => f.group === 'metal' && f.path === 'gsr'));
  }
  let etf = { nodes: [{ id: 'p', type: 'product', data: { symbol: '518880' } }, { id: 'i', type: 'indicator', data: { field: 'gsr', op: 'gte', value: 40 } }], edges: [{ source: 'p', target: 'i' }] };
  assert.deepEqual(reconcileProductIndicators(etf), etf);
  assert.ok(indicatorFieldsForNode(etf.nodes[1], etf).some((f) => f.path === 'xau_usd'));
});
