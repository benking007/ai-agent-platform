import test from 'node:test';
import assert from 'node:assert/strict';
import { DATA_FACTORS } from '../data/dataFactors.js';
import { DATA_INTERFACES } from '../data/dataInterfaces.js';
import { createNode, deserializeGraph, isScreenSpecFactor } from './workflowGraph.js';
import { nodeReadiness, readinessSummary } from './workflowReadiness.js';
import { dictionaries } from './i18n.js';

const screenFactor = DATA_FACTORS.find((item) => isScreenSpecFactor(item));
const catalogFactor = DATA_FACTORS.find((item) => !isScreenSpecFactor(item) && item.key);
const api = DATA_INTERFACES[0];

function graphOf(nodes, edges = []) {
  return { nodes, edges };
}

function node(id, type, data = {}) {
  return { id, type, position: { x: 0, y: 0 }, data };
}

test('readiness catalogs exist for each missing-field case', () => {
  assert.ok(screenFactor, 'need a screen_spec factor');
  assert.ok(catalogFactor, 'need a catalog factor');
  assert.ok(api?.path);
});

test('data_api is red without an interface endpoint/path', () => {
  const apiNode = node('api', 'data_api', { apiKey: '' });
  const result = nodeReadiness(graphOf([apiNode]), apiNode);
  assert.equal(result.ready, false);
  assert.ok(result.reasons.includes('missingApi'));
  assert.ok(result.reasons.includes('isolated'));
});

test('data_api is green when a catalog interface is selected and linked', () => {
  const apiNode = node('api', 'data_api', { apiKey: api.key, endpoint: api.path });
  const promptNode = node('p', 'prompt', { text: 'hello' });
  const outputNode = node('o', 'output', { format: 'markdown' });
  const g = graphOf(
    [apiNode, promptNode, outputNode],
    [
      { id: 'e1', source: 'api', target: 'p', sourceHandle: 'dataset', targetHandle: 'dataset' },
      { id: 'e2', source: 'p', target: 'o', sourceHandle: 'text', targetHandle: 'text' },
    ],
  );
  assert.equal(nodeReadiness(g, apiNode).ready, true);
  assert.deepEqual(nodeReadiness(g, apiNode).reasons, []);
});

function linkedApiGraph(apiData) {
  const apiNode = node('api', 'data_api', apiData);
  const promptNode = node('p', 'prompt', { text: 'hello' });
  const outputNode = node('o', 'output', { format: 'markdown' });
  const g = graphOf(
    [apiNode, promptNode, outputNode],
    [
      { id: 'e1', source: 'api', target: 'p', sourceHandle: 'dataset', targetHandle: 'dataset' },
      { id: 'e2', source: 'p', target: 'o', sourceHandle: 'text', targetHandle: 'text' },
    ],
  );
  return nodeReadiness(g, apiNode);
}

test('data_api outside the runnable policy surface is red with apiNotRunnable', () => {
  // Legacy nodes that picked /flash/*, /onepage or a write-style POST before ADR-0002 hid them.
  for (const data of [
    { apiKey: 'api_latest', endpoint: '/flash/latest' },
    { apiKey: 'onepage_page', endpoint: '/onepage' },
    { apiKey: 'sentiment_refresh', endpoint: '/api/v1/sentiment/refresh', method: 'POST' },
    { apiKey: 'x', endpoint: '/api/v1/cron/tasks' },
    { apiKey: 'api_source_latest', endpoint: '/api/v1/sources/{source_id}/latest', params: { source_id: 'admin' } },
    { apiKey: 'kline_stock', endpoint: '/api/v1/kline/stock/{code}', params: { code: '../x' } },
  ]) {
    const result = linkedApiGraph(data);
    assert.deepEqual(result.reasons, ['apiNotRunnable'], JSON.stringify(data));
    assert.ok(result.reasonKeys.includes('workflowRun.apiNotRunnable'));
  }
  // A policed legacyEndpoint rescues the node, mirroring the backend fallback order.
  assert.deepEqual(linkedApiGraph({ apiKey: 'api_latest', endpoint: '/flash/latest', legacyEndpoint: '/api/v1/realtime/quotes' }).reasons, []);
});

test('data_api templates are green when slots are bound or inferable, red otherwise', () => {
  assert.deepEqual(linkedApiGraph({ apiKey: 'kline_stock', endpoint: '/api/v1/kline/stock/{code}', params: { code: '600519' } }).reasons, []);
  // code is inferred from the task objective at run time.
  assert.deepEqual(linkedApiGraph({ apiKey: 'kline_stock', endpoint: '/api/v1/kline/stock/{code}', params: {} }).reasons, []);
  assert.deepEqual(linkedApiGraph({ apiKey: 'api_source_latest', endpoint: '/api/v1/sources/{source_id}/latest', params: { source_id: 'ths_flash' } }).reasons, []);
  const missing = linkedApiGraph({ apiKey: 'api_source_latest', endpoint: '/api/v1/sources/{source_id}/latest', params: { limit: 20 } });
  assert.deepEqual(missing.reasons, ['missingPathParam']);
  assert.ok(missing.reasonKeys.includes('workflowRun.missingPathParam'));
  // Two slots: one inferable, one not → still the non-inferable one blocks.
  assert.deepEqual(
    linkedApiGraph({ apiKey: 'api_source_item', endpoint: '/api/v1/sources/{source_id}/item/{item_id}', params: { source_id: 'ths_flash' } }).reasons,
    ['missingPathParam'],
  );
});

test('data_factor is red without factorKey', () => {
  const factorNode = node('f', 'data_factor', { factorKey: '' });
  const result = nodeReadiness(graphOf([factorNode]), factorNode);
  assert.equal(result.ready, false);
  assert.ok(result.reasons.includes('missingFactor'));
});

test('screen factor is red without condition.op/value', () => {
  const factorNode = node('f', 'data_factor', { factorKey: screenFactor.key });
  const result = nodeReadiness(graphOf([factorNode]), factorNode);
  assert.equal(result.ready, false);
  assert.ok(result.reasons.includes('missingCondition'));
  assert.equal(result.reasons.includes('missingFactor'), false);
});

test('screen factor with op and value can be ready when linked', () => {
  const factorNode = node('f', 'data_factor', {
    factorKey: screenFactor.key,
    condition: { op: 'gt', value: 1 },
  });
  const promptNode = node('p', 'prompt', { text: 'hello' });
  const outputNode = node('o', 'output', { format: 'html' });
  const g = graphOf(
    [factorNode, promptNode, outputNode],
    [
      { id: 'e1', source: 'f', target: 'p', sourceHandle: 'factor', targetHandle: 'factor' },
      { id: 'e2', source: 'p', target: 'o', sourceHandle: 'text', targetHandle: 'text' },
    ],
  );
  assert.deepEqual(nodeReadiness(g, factorNode).reasons, []);
  assert.equal(nodeReadiness(g, factorNode).ready, true);
});

test('catalog factor only requires factorKey, not a condition', () => {
  const factorNode = node('f', 'data_factor', { factorKey: catalogFactor.key });
  const result = nodeReadiness(graphOf([factorNode]), factorNode);
  assert.equal(result.reasons.includes('missingCondition'), false);
  assert.equal(result.reasons.includes('missingFactor'), false);
  assert.ok(result.reasons.includes('isolated'));
});

test('prompt is red when text is empty', () => {
  const promptNode = node('p', 'prompt', { text: '   ' });
  const result = nodeReadiness(graphOf([promptNode]), promptNode);
  assert.ok(result.reasons.includes('missingPrompt'));
});

test('output is red when format is missing', () => {
  const outputNode = node('o', 'output', {});
  const result = nodeReadiness(graphOf([outputNode]), outputNode);
  assert.ok(result.reasons.includes('missingFormat'));
});

test('notify is red when channel is missing', () => {
  const notifyNode = node('n', 'notify', { channel: '' });
  const result = nodeReadiness(graphOf([notifyNode]), notifyNode);
  assert.ok(result.reasons.includes('missingChannel'));
});

test('unlinked nodes are red even when fields are complete', () => {
  const promptNode = node('p', 'prompt', { text: 'ready text' });
  const result = nodeReadiness(graphOf([promptNode]), promptNode);
  assert.ok(result.reasons.includes('isolated'));
  assert.equal(result.ready, false);
});

test('incompatible edges mark both endpoints red', () => {
  const promptNode = node('p', 'prompt', { text: 'hello' });
  const apiNode = node('api', 'data_api', { apiKey: api.key, endpoint: api.path });
  const g = graphOf(
    [promptNode, apiNode],
    [{ id: 'bad', source: 'p', target: 'api', sourceHandle: 'text', targetHandle: 'dataset' }],
  );
  const promptReady = nodeReadiness(g, promptNode);
  const apiReady = nodeReadiness(g, apiNode);
  assert.ok(promptReady.reasons.includes('linkInvalid'));
  assert.ok(apiReady.reasons.includes('linkInvalid'));
  assert.equal(promptReady.ready, false);
  assert.equal(apiReady.ready, false);
});

test('readinessSummary counts ready vs not-ready nodes', () => {
  const readyApi = node('api', 'data_api', { apiKey: api.key, endpoint: api.path });
  const emptyPrompt = node('p', 'prompt', { text: '' });
  const summary = readinessSummary(graphOf(
    [readyApi, emptyPrompt],
    [{ id: 'e1', source: 'api', target: 'p', sourceHandle: 'dataset', targetHandle: 'dataset' }],
  ));
  assert.equal(summary.nodes.api.ready, true);
  assert.equal(summary.nodes.p.ready, false);
  assert.ok(summary.nodes.p.reasons.includes('missingPrompt'));
  assert.equal(summary.readyCount, 1);
  assert.equal(summary.notReadyCount, 1);
  assert.equal(summary.allReady, false);
});

test('createNode factories still deserialize into the same readiness rules', () => {
  const built = createNode('notify');
  const result = nodeReadiness(graphOf([built]), built);
  assert.ok(result.reasons.includes('missingChannel'));
  assert.ok(result.reasons.includes('isolated'));
});

test('workflowRun i18n keys exist as zh/en pairs for every reason', () => {
  const reasons = [
    'missingApi', 'apiNotRunnable', 'missingPathParam', 'missingFactor', 'missingCondition', 'missingPrompt',
    'missingFormat', 'missingChannel', 'missingScript', 'missingGateField',
    'missingGateOp', 'missingGateValue', 'missingWatchField', 'missingWatchOp',
    'missingWatchValue', 'missingWatchInterval', 'invalidWatchInterval',
    'missingWatchAction', 'missingUpstream', 'missingDownstream',
    'isolated', 'linkInvalid', 'cycle',
    'ready', 'run', 'stop', 'noArtifact',
  ];
  for (const language of ['zh', 'en']) {
    for (const reason of reasons) {
      const key = `workflowRun.${reason}`;
      assert.equal(typeof dictionaries[language][key], 'string', key);
      assert.ok(dictionaries[language][key].trim(), key);
    }
  }
});

test('scheduler nodes participate in readiness with explicit reasons', () => {
  const script = node('s', 'data_script', { scriptKey: '' });
  assert.ok(nodeReadiness(graphOf([script]), script).reasons.includes('missingScript'));
  const watch = node('w', 'watch', {
    scriptKey: 'gold', field: 'close', op: 'gt', value: 1, intervalSec: 10,
  });
  const watchReady = nodeReadiness(graphOf([watch]), watch);
  assert.ok(watchReady.reasons.includes('invalidWatchInterval'));
  assert.ok(watchReady.reasonKeys.includes('workflowRun.invalidWatchInterval'));
  const gate = node('g', 'gate', { field: 'close', op: 'gte', value: 10, onMiss: 'silent' });
  const promptNode = node('p', 'prompt', { text: 'hello' });
  const outputNode = node('o', 'output', { format: 'markdown' });
  const readyScript = node('s2', 'data_script', { scriptKey: 'gold_spot', params: {} });
  const linked = graphOf(
    [readyScript, gate, promptNode, outputNode],
    [
      { id: 'e1', source: 's2', target: 'g', sourceHandle: 'dataset', targetHandle: 'dataset' },
      { id: 'e2', source: 'g', target: 'p', sourceHandle: 'dataset', targetHandle: 'dataset' },
      { id: 'e3', source: 'p', target: 'o', sourceHandle: 'text', targetHandle: 'text' },
    ],
  );
  assert.deepEqual(nodeReadiness(linked, readyScript).reasons, []);
  assert.deepEqual(nodeReadiness(linked, gate).reasons, []);
});

test('watch to data_script to gate to prompt to output to notify is all green', () => {
  const watchNode = node('w', 'watch', {
    scriptKey: 'gold_spot', field: 'close', op: 'gt', value: 1, intervalSec: 300, action: 'trigger_run',
  });
  const scriptNode = node('s', 'data_script', { scriptKey: 'gold_spot', params: {} });
  const gateNode = node('g', 'gate', { field: 'close', op: 'gte', value: 10, onMiss: 'silent' });
  const promptNode = node('p', 'prompt', { text: 'hello' });
  const outputNode = node('o', 'output', { format: 'markdown' });
  const notifyNode = node('n', 'notify', { channel: 'feishu' });
  const g = graphOf(
    [watchNode, scriptNode, gateNode, promptNode, outputNode, notifyNode],
    [
      { id: 'e1', source: 'w', target: 's' },
      { id: 'e2', source: 's', target: 'g' },
      { id: 'e3', source: 'g', target: 'p' },
      { id: 'e4', source: 'p', target: 'o' },
      { id: 'e5', source: 'o', target: 'n' },
    ],
  );
  const summary = readinessSummary(g);
  assert.equal(summary.allReady, true);
  assert.equal(summary.readyCount, 6);
  assert.equal(summary.notReadyCount, 0);
  for (const id of ['w', 's', 'g', 'p', 'o', 'n']) {
    assert.equal(summary.nodes[id].ready, true, id);
    assert.deepEqual(summary.nodes[id].reasons, [], id);
  }
});

test('indicator readiness rejects gold field on a stock product', () => {
  const product = node('p', 'product', { symbol: '600519.SH' });
  const indicator = node('i', 'indicator', { field: 'gsr', op: 'gte', value: 40 });
  const trigger = node('t', 'trigger', { intervalSec: 60, dailyLimit: 3, offHours: false });
  const prompt = node('pr', 'prompt', { text: 'hello' });
  const g = graphOf(
    [product, indicator, trigger, prompt],
    [
      { id: 'e1', source: 'p', target: 'i' },
      { id: 'e2', source: 'i', target: 't' },
      { id: 'e3', source: 't', target: 'pr' },
    ],
  );
  const result = nodeReadiness(g, indicator);
  assert.equal(result.ready, false);
  assert.ok(result.reasons.includes('flow.indicator.mismatch'));
});

test('deserializeGraph does not hide a caller-supplied missing format', () => {
  const raw = node('o', 'output', {});
  const graph = deserializeGraph(graphOf([raw]));
  assert.equal(graph.nodes[0].data.format, 'markdown');
  assert.ok(nodeReadiness(graphOf([raw]), raw).reasons.includes('missingFormat'));
});
