import test from 'node:test';
import assert from 'node:assert/strict';
import { dictionaries, translate } from './i18n.js';
import {
  DEFAULT_WATCH_ACTION,
  DEFAULT_WATCH_COOLDOWN_SEC,
  DEFAULT_WATCH_INTERVAL_SEC,
  GATE_ON_MISS,
  GATE_OPS,
  MIN_WATCH_INTERVAL_SEC,
  extractSentinelDecisions,
  fetchAutomationSignals,
  fetchScriptLibrary,
  formatDurationMs,
  formatGateExpression,
  formatWatchSummary,
  hasGateValue,
  isNoHitRun,
  isSentinelNodeType,
  normalizeDataScriptData,
  normalizeGateData,
  normalizeScriptLibrary,
  normalizeSignals,
  normalizeWatchData,
  normalizeWatchTestResult,
  partitionRunsByHit,
  runHitMessage,
  runSentinelReason,
  runWatchTest,
  schedulerLinkReasons,
  schedulerOwnReasons,
  scriptParamSpecs,
} from './workflowScheduler.js';

test('data_script / gate / watch normalize to frozen fields and safe defaults', () => {
  assert.deepEqual(normalizeDataScriptData({
    script_key: ' gold_spot ',
    script_label: '现货金',
    script_label_en: 'Spot gold',
    params: { symbol: 'XAU', nested: { n: 1 } },
    timeout_sec: '12.8',
    note: '  daily  ',
  }), {
    scriptKey: 'gold_spot',
    scriptLabel: '现货金',
    scriptLabelEn: 'Spot gold',
    params: { symbol: 'XAU', nested: { n: 1 } },
    timeoutSec: 12,
    note: 'daily',
  });
  assert.deepEqual(normalizeDataScriptData({ params: [] }), {
    scriptKey: '', scriptLabel: '', scriptLabelEn: '', params: {},
  });
  assert.deepEqual(normalizeGateData({ field: ' close ', op: 'GTE', value: '3.5', onMiss: 'notify' }), {
    field: 'close', op: '', value: '3.5', onMiss: GATE_ON_MISS,
  });
  assert.deepEqual(normalizeGateData({ field: 'flag', op: 'truthy', value: '' }), {
    field: 'flag', op: 'truthy', onMiss: GATE_ON_MISS,
  });
  assert.deepEqual(normalizeWatchData({}), {
    scriptKey: '',
    scriptLabel: '',
    scriptLabelEn: '',
    params: {},
    intervalSec: DEFAULT_WATCH_INTERVAL_SEC,
    field: '',
    op: '',
    value: '',
    cooldownSec: DEFAULT_WATCH_COOLDOWN_SEC,
    action: DEFAULT_WATCH_ACTION,
  });
  assert.deepEqual(normalizeWatchData({
    scriptKey: 'px',
    intervalSec: 45,
    field: 'last',
    op: 'gt',
    value: 10,
    cooldownSec: 90,
    action: 'notify_only',
  }).intervalSec, 45);
});

test('gate expression and watch card summary stay readable', () => {
  const t = (key) => translate(key, {}, 'zh');
  assert.equal(formatGateExpression({ field: 'close', op: 'gte', value: 100 }, t), 'close 大于等于 100');
  assert.equal(formatGateExpression({ field: 'ready', op: 'truthy' }, t), 'ready 为真');
  assert.equal(formatWatchSummary({
    scriptKey: 'gold_spot', scriptLabel: '现货金', intervalSec: 120, cooldownSec: 600,
  }, t), '现货金 · 120s / 600s');
  assert.equal(hasGateValue({ op: 'truthy' }), true);
  assert.equal(hasGateValue({ op: 'gt', value: '' }), false);
  assert.equal(hasGateValue({ op: 'eq', value: 0 }), true);
});

test('script library and signals tolerate missing / alternate payloads', () => {
  assert.deepEqual(normalizeScriptLibrary(null), []);
  assert.deepEqual(normalizeScriptLibrary({ foo: 1 }), []);
  const scripts = normalizeScriptLibrary({
    items: [
      { key: 'a', name: '脚本A', nameEn: 'Script A', params: [{ name: 'n', type: 'int', required: true }] },
      { script_key: 'a', name: 'dup' },
      { name: 'no-key' },
    ],
  });
  assert.equal(scripts.length, 1);
  assert.equal(scripts[0].key, 'a');
  assert.equal(scripts[0].labelEn, 'Script A');
  assert.deepEqual(scriptParamSpecs(scripts[0]), [
    { name: 'n', type: 'number', required: true, description: '' },
  ]);
  assert.deepEqual(normalizeSignals({ hits: [{ created_at: '2026-09-15', node_id: 'g1', reason: 'hit', count: 3 }] }), [
    { time: '2026-09-15', node: 'g1', reason: 'hit', count: 3 },
  ]);
  assert.deepEqual(normalizeSignals(undefined), []);
});

test('fetch helpers stay empty on 404 / thrown fetchers', async () => {
  const missing = Object.assign(new Error('gone'), { status: 404 });
  assert.deepEqual(await fetchScriptLibrary(async () => { throw missing; }), { scripts: [], unavailable: true });
  assert.deepEqual(await fetchAutomationSignals('t1', async () => { throw missing; }), { signals: [], unavailable: true });
  assert.deepEqual(await fetchAutomationSignals('', async () => []), { signals: [], unavailable: true });
  assert.deepEqual(await runWatchTest('t1', async () => { throw missing; }), {
    unavailable: true, result: null, error: '',
  });
  assert.deepEqual(await runWatchTest('t1', async () => ({ hit: true, reason: 'close > 1', duration_ms: 80 })), {
    unavailable: false,
    result: { hit: true, reason: 'close > 1', durationMs: 80, message: '', field: '', value: '' },
    error: '',
  });
});

test('no_hit runs partition and expose reason / duration / hit message', () => {
  const runs = [
    { id: 1, status: 'success', hit_message: '突破' },
    { id: 2, outcome_status: 'no_hit', reason: 'close < 10', duration_ms: 1200 },
    { id: 3, status: 'silent', sentinel_reason: 'cooldown' },
  ];
  const { hits, noHits } = partitionRunsByHit(runs);
  assert.deepEqual(hits.map((item) => item.id), [1]);
  assert.deepEqual(noHits.map((item) => item.id), [2, 3]);
  assert.equal(isNoHitRun(runs[1]), true);
  assert.equal(runSentinelReason(runs[1]), 'close < 10');
  assert.equal(runHitMessage(runs[0]), '突破');
  assert.equal(formatDurationMs(1200), '1.2s');
  assert.equal(formatDurationMs(80), '80ms');
});

test('run / detail sentinel traces flatten without throwing', () => {
  assert.deepEqual(extractSentinelDecisions(null), []);
  const decisions = extractSentinelDecisions({
    sentinels: [{ node_id: 'w1', node_type: 'watch', hit: false, reason: 'no tick', duration_ms: 40 }],
    run: { sentinel: { node: 'g1', hit: true, reason: 'close >= 10' } },
    gates: [{ path: 'quality', score: 1 }],
  });
  assert.equal(decisions.length, 2);
  assert.equal(decisions[0].hit, false);
  assert.equal(decisions[1].nodeName, 'g1');
  assert.deepEqual(normalizeWatchTestResult({ result: { matched: true, explanation: 'ok' } }).hit, true);
});

test('scheduler readiness reasons cover missing config and watch interval', () => {
  assert.ok(isSentinelNodeType('gate'));
  assert.deepEqual(schedulerOwnReasons({ type: 'data_script', data: {} }), ['missingScript']);
  assert.ok(schedulerOwnReasons({ type: 'gate', data: { field: '', op: '' } }).includes('missingGateField'));
  assert.ok(schedulerOwnReasons({ type: 'gate', data: { field: 'x', op: 'gt' } }).includes('missingGateValue'));
  assert.deepEqual(schedulerOwnReasons({
    type: 'watch',
    data: { scriptKey: 'a', field: 'x', op: 'gt', value: 1, intervalSec: 30 },
  }), ['invalidWatchInterval']);
  assert.ok(schedulerOwnReasons({
    type: 'watch',
    data: { scriptKey: 'a', field: 'x', op: 'eq', value: 1 },
  }).includes('missingWatchInterval'));
  assert.ok(schedulerOwnReasons({
    type: 'watch',
    data: { scriptKey: 'a', field: 'x', op: 'eq', value: 1, intervalSec: DEFAULT_WATCH_INTERVAL_SEC },
  }).length === 0);
  assert.ok(GATE_OPS.includes('contains'));
  assert.equal(MIN_WATCH_INTERVAL_SEC, 60);
  const topo = {
    nodes: [{ id: 'g', type: 'gate' }, { id: 'p', type: 'prompt' }],
    edges: [],
  };
  assert.ok(schedulerLinkReasons({ id: 'g', type: 'gate' }, topo).includes('missingUpstream'));
  assert.ok(schedulerLinkReasons({ id: 'g', type: 'gate' }, topo).includes('missingDownstream'));
});

test('scheduler i18n keys stay paired in zh/en', () => {
  const keys = [
    'workflowNode.nodeDataScript', 'workflowNode.nodeGate', 'workflowNode.nodeWatch',
    'workflowNode.opContains', 'workflowNode.opTruthy',
    'workflowRun.missingScript', 'workflowRun.invalidWatchInterval', 'workflowRun.noHit',
    'automations.noHitRuns', 'automations.signalsTitle', 'automations.watchTest',
    'common.expand', 'common.collapse',
  ];
  for (const language of ['zh', 'en']) {
    for (const key of keys) {
      assert.equal(typeof dictionaries[language][key], 'string', key);
      assert.ok(dictionaries[language][key].trim(), key);
    }
  }
});
