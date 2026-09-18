import test from 'node:test';
import assert from 'node:assert/strict';
import { dictionaries, translate } from './i18n.js';
import {
  DEFAULT_WATCH_ACTION,
  DEFAULT_WATCH_COOLDOWN_SEC,
  DEFAULT_WATCH_INTERVAL_SEC,
  DEFAULT_WATCH_OFF_HOURS,
  GATE_ON_MISS,
  GATE_OPS,
  MIN_WATCH_INTERVAL_SEC,
  applyTestFieldToGateData,
  collectGateFieldOptions,
  defaultGateOpForFieldType,
  extractSentinelDecisions,
  fetchAutomationSignals,
  fetchScriptLibrary,
  fieldTypeOf,
  flattenScriptFields,
  formatDurationMs,
  formatGateExpression,
  formatWatchSummary,
  gateOpsForFieldType,
  hasGateValue,
  isGateValueTypeConflict,
  isNoHitRun,
  isSentinelNodeType,
  mergeGateFieldOptions,
  normalizeDataScriptData,
  normalizeGateData,
  normalizeParamSpecs,
  normalizeScriptLibrary,
  scriptHasFieldMetadata,
  scriptLibraryGroup,
  sortScriptLibraryOptions,
  filterWatchScripts,
  normalizeSignals,
  normalizeWatchData,
  normalizeWatchTestResult,
  partitionRunsByHit,
  resolveGateOps,
  runHitMessage,
  runSentinelReason,
  runWatchTest,
  schedulerLinkReasons,
  schedulerOwnReasons,
  scriptOutputType,
  scriptParamSpecs,
  listGateFieldPickerOptions,
  pinCurrentGateFieldOption,
  searchGateFieldOptions,
  formatScriptOptionLabel,
  formatGateFieldOptionLabel,
  scriptPickerDisplay,
  gateFieldPickerDisplay,
  gateFieldPickerEcho,
  scriptOutputRole,
  isBaseField,
  isStateField,
  isMetaField,
  describeCondition,
  applyBaseFieldRewrite,
  applyCompareMode,
  baseFieldOptions,
  selectableGateFieldOptions,
  rewriteBaseFieldAsLastCompare,
  gateOpsForField,
  stateOptionLabel,
  fieldSubjectLabel,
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
    dailyLimit: 0,
    action: DEFAULT_WATCH_ACTION,
    offHours: DEFAULT_WATCH_OFF_HOURS,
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

test('watch dailyLimit defaults to unlimited and normalizes integers within 0–100', () => {
  for (const [raw, expected] of [
    [undefined, 0], [null, 0], ['', 0], ['  ', 0], [0, 0], ['0', 0],
    [1, 1], ['12', 12], [12.8, 12], ['12.8', 12], [100, 100],
    [101, 100], [-1, 0], ['invalid', 0], [NaN, 0], [Infinity, 0],
  ]) {
    const parsed = normalizeWatchData({ dailyLimit: raw });
    assert.equal(parsed.dailyLimit, expected, String(raw));
    assert.equal(normalizeWatchData(parsed).dailyLimit, expected);
  }
});

test('watch offHours defaults false, accepts true, missing legacy falls back, and save passes through', () => {
  assert.equal(DEFAULT_WATCH_OFF_HOURS, false);
  assert.equal(normalizeWatchData({}).offHours, false);
  assert.equal(normalizeWatchData({ offHours: true }).offHours, true);
  assert.equal(normalizeWatchData({ offHours: false }).offHours, false);
  assert.equal(normalizeWatchData({ scriptKey: 'gold_spot', intervalSec: 90 }).offHours, false);
  assert.equal(normalizeWatchData({ off_hours: true }).offHours, true);
  assert.equal(normalizeWatchData({ offHours: 'true' }).offHours, false);
  const saved = normalizeWatchData(normalizeWatchData({
    scriptKey: 'px',
    intervalSec: 120,
    field: 'last',
    op: 'gt',
    value: 10,
    cooldownSec: 90,
    action: 'notify_only',
    offHours: true,
  }));
  assert.equal(saved.offHours, true);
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

test('watch summary shows daily caps in both languages and omits unlimited caps', () => {
  const data = { scriptKey: 'gold_spot', scriptLabel: '现货金', scriptLabelEn: 'Spot gold', intervalSec: 120, cooldownSec: 600 };
  for (const lang of ['zh', 'en']) {
    const t = (key) => translate(key, {}, lang);
    const base = `${lang === 'en' ? 'Spot gold' : '现货金'} · 120s / 600s`;
    for (const dailyLimit of [undefined, '', 0]) {
      assert.equal(formatWatchSummary({ ...data, dailyLimit }, t, lang), base);
    }
    assert.equal(formatWatchSummary({ ...data, dailyLimit: 5 }, t, lang),
      `${base}${lang === 'en' ? ' · daily 5' : ' · 日限 5 次'}`);
  }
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
  assert.deepEqual(scripts[0].outputs, []);
  assert.equal(scripts[0].metadataMissing, false);
  assert.equal(scripts[0].internal, false);
  const documented = normalizeScriptLibrary([{
    key: 'gold',
    metadataMissing: true,
    outputs: [{ path: 'close', type: 'float', label: '收盘价', unit: 'USD', example: 2650 }],
  }])[0];
  assert.equal(documented.metadataMissing, true);
  assert.deepEqual(documented.outputs, [
    { path: 'close', type: 'number', label: '收盘价', labelEn: '', unit: 'USD', example: 2650, role: 'threshold', options: [] },
  ]);
  assert.equal(normalizeScriptLibrary([{ key: 'compute_event', internal: true }])[0].internal, true);
  assert.equal(normalizeScriptLibrary([{ key: 'market_quote', watchVisible: true }])[0].watchVisible, true);
  assert.equal(normalizeScriptLibrary([{ key: 'tech_snapshot', watch_visible: true }])[0].watchVisible, true);
  assert.equal(Object.hasOwn(normalizeScriptLibrary([{ key: 'plain' }])[0], 'watchVisible'), false);
  assert.deepEqual(normalizeSignals({ hits: [{ created_at: '2026-09-15', node_id: 'g1', reason: 'hit', count: 3 }] }), [
    { time: '2026-09-15', node: 'g1', reason: 'hit', count: 3 },
  ]);
  assert.deepEqual(normalizeSignals(undefined), []);
});

test('normalizeParamSpecs parses JSON Schema objects, enums, required, and arrays', () => {
  const schema = {
    type: 'object',
    required: ['symbol'],
    properties: {
      symbol: { type: 'string', description: '代码' },
      market: { type: 'string', default: 'A', enum: ['A', 'HK', 'US'] },
      days: { type: 'integer', minimum: 1, default: 120 },
      tags: { type: 'array', description: '标签' },
      flag: { type: 'boolean' },
    },
  };
  const specs = normalizeParamSpecs(schema);
  assert.deepEqual(specs.map((item) => item.name), ['symbol', 'market', 'days', 'tags', 'flag']);
  assert.deepEqual(specs.find((item) => item.name === 'symbol'), {
    name: 'symbol', type: 'string', required: true, description: '代码',
  });
  assert.deepEqual(specs.find((item) => item.name === 'market'), {
    name: 'market', type: 'enum', required: false, description: '', enum: ['A', 'HK', 'US'], default: 'A',
  });
  assert.equal(specs.find((item) => item.name === 'days').type, 'number');
  assert.equal(specs.find((item) => item.name === 'days').required, false);
  assert.equal(specs.find((item) => item.name === 'days').default, 120);
  assert.equal(specs.find((item) => item.name === 'days').minimum, 1);
  assert.match(specs.find((item) => item.name === 'days').description, /≥1/);
  assert.deepEqual(specs.find((item) => item.name === 'tags'), {
    name: 'tags', type: 'array', required: false, description: '标签',
  });
  assert.equal(specs.find((item) => item.name === 'flag').type, 'boolean');
  assert.deepEqual(normalizeParamSpecs([]), []);
  assert.deepEqual(normalizeParamSpecs({ type: 'object', properties: {} }), []);
  assert.deepEqual(normalizeParamSpecs([{ name: 'n', type: 'int', required: true }]), [
    { name: 'n', type: 'number', required: true, description: '' },
  ]);

  const fromLibrary = normalizeScriptLibrary([{
    key: 'tech_snapshot',
    params: [],
    paramsSchema: schema,
  }])[0];
  assert.deepEqual(scriptParamSpecs(fromLibrary).map((item) => item.name), [
    'symbol', 'market', 'days', 'tags', 'flag',
  ]);
  assert.equal(scriptParamSpecs(fromLibrary).find((item) => item.name === 'market').type, 'enum');
  assert.equal(scriptParamSpecs(fromLibrary).find((item) => item.name === 'symbol').required, true);

  const arrayWins = normalizeScriptLibrary([{
    key: 'mixed',
    params: [{ name: 'only', type: 'string' }],
    paramsSchema: schema,
  }])[0];
  assert.deepEqual(scriptParamSpecs(arrayWins).map((item) => item.name), ['only']);

  const viaSchemaKey = normalizeScriptLibrary([{
    key: 'via_schema',
    schema: { type: 'object', required: ['symbol'], properties: { symbol: { type: 'string' } } },
  }])[0];
  assert.equal(scriptParamSpecs(viaSchemaKey)[0].required, true);
});

for (const shape of ['array', 'schema']) {
  const normalize = (spec) => normalizeParamSpecs(shape === 'array'
    ? [{ name: 'pool_type', ...spec }]
    : { type: 'object', properties: { pool_type: spec } })[0];

  test(`${shape}: normalizeParamSpecs preserves valid showWhen dependencies`, () => {
    for (const showWhen of [
      { pool_type: ['list'] },
      { pool_type: ['auto', 'top'], market: ['hk'] },
      Object.assign(Object.create(null), { pool_type: ['index'] }),
      {},
    ]) {
      const normalized = normalize({ showWhen });
      assert.deepEqual(normalized.showWhen, { ...showWhen });
      assert.notEqual(normalized.showWhen, showWhen);
      for (const dep of Object.keys(showWhen)) assert.notEqual(normalized.showWhen[dep], showWhen[dep]);
      assert.deepEqual(normalizeParamSpecs([normalized]), [normalized]);
    }
  });

  test(`${shape}: normalizeParamSpecs ignores the entire invalid showWhen field`, () => {
    const invalidValues = [
      undefined, null, false, 1, 'list', [], new Date(), new Map(),
      Object.create({ pool_type: ['list'] }),
      { pool_type: 'list' }, { pool_type: [] }, { pool_type: [null] },
      { pool_type: ['list', 1] }, { pool_type: [''] }, { pool_type: ['  '] },
      { pool_type: new Array(1) }, { pool_type: ['list'], market: [] },
    ];
    for (const showWhen of invalidValues) {
      assert.deepEqual(normalize({ type: 'string', showWhen }), {
        name: 'pool_type', type: 'string', required: false, description: '',
      });
    }
  });

  test(`${shape}: normalizeParamSpecs preserves bilingual titles and enum names`, () => {
    const spec = {
      type: 'string', title: '股票池', titleEn: 'Pool type', description: '选择股票池',
      enum: ['auto', 'list'], enumNames: ['自动', '指定列表'], enumNamesEn: ['Automatic', 'List'], default: 'auto',
    };
    const normalized = normalize(spec);
    assert.deepEqual(normalized, {
      name: 'pool_type', ...spec, type: 'enum', required: false,
    });
    assert.notEqual(normalized.enumNames, spec.enumNames);
    assert.notEqual(normalized.enumNamesEn, spec.enumNamesEn);
    assert.deepEqual(normalizeParamSpecs([normalized]), [normalized]);
  });

  test(`${shape}: normalizeParamSpecs rejects invalid label types and enum name lengths`, () => {
    for (const invalid of [null, 3, {}, [], true]) {
      const normalized = normalize({ title: invalid, titleEn: invalid });
      assert.equal(Object.hasOwn(normalized, 'title'), false);
      assert.equal(Object.hasOwn(normalized, 'titleEn'), false);
    }
    for (const invalid of [null, '自动', {}, [], ['自动'], ['自动', '列表', '多余'], ['自动', 1], ['自动', null], ['自动', {}], new Array(2)]) {
      for (const key of ['enumNames', 'enumNamesEn']) {
        const validKey = key === 'enumNames' ? 'enumNamesEn' : 'enumNames';
        const normalized = normalize({ enum: ['auto', 'list'], [key]: invalid, [validKey]: ['A', 'B'] });
        assert.equal(Object.hasOwn(normalized, key), false);
        assert.deepEqual(normalized[validKey], ['A', 'B']);
        assert.deepEqual(normalized.enum, ['auto', 'list']);
      }
    }
    for (const enumValue of [undefined, [], 'auto']) {
      const normalized = normalize({ enum: enumValue, enumNames: ['自动'], enumNamesEn: ['Automatic'] });
      assert.equal(Object.hasOwn(normalized, 'enumNames'), false);
      assert.equal(Object.hasOwn(normalized, 'enumNamesEn'), false);
    }
  });

  test(`${shape}: normalizeParamSpecs keeps missing metadata optional and trims blank labels`, () => {
    assert.deepEqual(normalize({ type: 'string', enum: ['auto', 'list'] }), {
      name: 'pool_type', type: 'enum', required: false, description: '', enum: ['auto', 'list'],
    });
    const normalized = normalize({
      title: '  ', titleEn: ' Pool type ', enum: ['auto', 'list'],
      enumNames: [' 自动 ', '  '], enumNamesEn: ['Automatic', 'List'],
    });
    assert.equal(Object.hasOwn(normalized, 'title'), false);
    assert.equal(normalized.titleEn, 'Pool type');
    assert.deepEqual(normalized.enumNames, ['自动', '']);
    assert.deepEqual(normalized.enumNamesEn, ['Automatic', 'List']);
  });

  test(`${shape}: normalizeParamSpecs keeps enum labels aligned when undefined values are removed`, () => {
    const normalized = normalize({
      enum: ['auto', undefined, 'list'],
      enumNames: ['自动', '无效', '列表'], enumNamesEn: ['Automatic', 'Invalid', 'List'],
    });
    assert.deepEqual(normalized.enum, ['auto', 'list']);
    assert.deepEqual(normalized.enumNames, ['自动', '列表']);
    assert.deepEqual(normalized.enumNamesEn, ['Automatic', 'List']);
    const mismatched = normalize({ enum: ['auto', undefined, 'list'], enumNames: ['自动', '无效'] });
    assert.equal(Object.hasOwn(mismatched, 'enumNames'), false);
  });
}

test('normalizeParamSpecs keeps format=security and autoFrom=symbol', () => {
  const specs = normalizeParamSpecs({
    type: 'object',
    required: ['symbol'],
    properties: {
      symbol: { type: 'string', format: 'security', description: '代码' },
      market: { type: 'string', enum: ['A', 'HK', 'US'], autoFrom: 'symbol' },
    },
  });
  assert.equal(specs.find((item) => item.name === 'symbol').format, 'security');
  assert.equal(specs.find((item) => item.name === 'market').autoFrom, 'symbol');
  assert.deepEqual(normalizeParamSpecs([{ name: 'ts_code', type: 'string', format: 'security' }])[0], {
    name: 'ts_code', type: 'string', required: false, description: '', format: 'security',
  });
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
    result: { hit: true, reason: 'close > 1', durationMs: 80, message: '', field: '', value: '', scriptFields: {} },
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
    'workflowNode.nodeBranch', 'workflowNode.hintBranch', 'workflowNode.branchSummary',
    'workflowNode.fieldBranchCases', 'workflowNode.branchHiddenHint',
    'workflowNode.promptTemplateHint',
    'workflowNode.opContains', 'workflowNode.opTruthy',
    'workflowNode.gateFieldNoOptions', 'workflowNode.gateFieldFromTest',
    'workflowNode.gateFieldCurrent',
    'workflowNode.gateOpStale', 'workflowNode.scriptMetadataMissing',
    'workflowNode.scriptGroupAvailable', 'workflowNode.scriptGroupOther',
    'workflowNode.scriptGroupInternal', 'workflowNode.scriptInternalMark',
    'workflowNode.scriptInternalHint', 'workflowNode.showInternalScripts',
    'workflowNode.scriptWatchClosed',
    'workflowNode.scriptWatchClosedHint', 'workflowNode.gateFieldNoOptionsInternal',
    'workflowNode.watchTestUseField', 'workflowNode.watchTestFields',
    'workflowNode.bilingualPair', 'workflowNode.fieldOptionLine',
    'workflowNode.fieldRoleGroupThreshold', 'workflowNode.fieldRoleGroupBase',
    'workflowNode.fieldRoleGroupState', 'workflowNode.fieldRoleGroupMeta',
    'workflowNode.fieldRoleBadgeBase',
    'workflowNode.fieldRoleBadgeState', 'workflowNode.baseFieldHint',
    'workflowNode.baseFieldRewrite', 'workflowNode.compareMode',
    'workflowNode.compareModeFixed', 'workflowNode.compareModeField',
    'workflowNode.fieldCompareField', 'workflowNode.conditionHit',
    'workflowNode.conditionHitNoTarget', 'workflowNode.conditionHitPending',
    'workflowNode.conditionValueUnset', 'workflowNode.conditionValueUnchosen',
    'workflowNode.conditionCompareUnchosen',
    'workflowNode.conditionOpBelow', 'workflowNode.conditionOpAbove',
    'workflowNode.securitySearchPlaceholder', 'workflowNode.securitySearchEmpty',
    'workflowNode.securityRemove', 'workflowNode.marketAuto', 'workflowNode.marketManual',
    'workflowNode.paramsAdvancedHidden', 'workflowNode.actionTriggerRun',
    'workflowNode.fieldOffHours', 'workflowNode.offHoursHint',
    'workflowNode.watchDailyLimit', 'workflowNode.watchDailyLimitHint',
    'workflowNode.marketUseAuto', 'workflowNode.marketAutoHint',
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

test('filterWatchScripts keeps whitelist, skips missing field, and retains current', () => {
  const quote = { key: 'market_quote', watchVisible: true, labelZh: '实时行情' };
  const tech = { key: 'tech_snapshot', watchVisible: true, labelZh: '技术指标快照' };
  const gold = { key: 'gold_spot', watchVisible: false, labelZh: '现货金' };
  assert.deepEqual(
    filterWatchScripts([quote, tech, gold], '').map((item) => item.key),
    ['market_quote', 'tech_snapshot'],
  );
  assert.equal(filterWatchScripts([quote, tech, gold], 'market_quote').some((item) => item.watchClosed), false);

  const missingField = [{ key: 'a' }, { scriptKey: 'b' }, { key: 'c', watchVisible: 'yes' }];
  assert.deepEqual(filterWatchScripts(missingField, 'a').map((item) => item.key || item.scriptKey), ['a', 'b', 'c']);
  assert.deepEqual(filterWatchScripts(null, '').map((item) => item.key), []);
  assert.deepEqual(filterWatchScripts(undefined, 'legacy').map((item) => item.key), []);

  const retained = filterWatchScripts([quote, gold], 'gold_spot');
  assert.deepEqual(retained.map((item) => item.key), ['gold_spot', 'market_quote']);
  assert.equal(retained[0].watchClosed, true);
  assert.equal(retained[0].labelZh, '现货金');

  const snake = filterWatchScripts([
    { script_key: 'market_quote', watch_visible: true },
    { script_key: 'gold_spot', watch_visible: false },
  ], 'gold_spot');
  assert.deepEqual(snake.map((item) => item.key || item.script_key), ['gold_spot', 'market_quote']);
  assert.equal(snake[0].watchClosed, true);

  const unknown = filterWatchScripts([quote], 'legacy_script');
  assert.equal(unknown[0].key, 'legacy_script');
  assert.equal(unknown[0].watchClosed, true);
  assert.deepEqual(unknown.slice(1).map((item) => item.key), ['market_quote']);

  const mixed = filterWatchScripts([
    { key: 'market_quote', watchVisible: true },
    { key: 'plain', watchVisible: 'true' },
  ], '');
  assert.deepEqual(mixed.map((item) => item.key), ['market_quote']);
});

test('sortScriptLibraryOptions orders available then other then internal without dropping', () => {
  const available = {
    key: 'gold_spot', metadataMissing: false,
    outputs: [{ path: 'close', type: 'number', label: '收盘价' }],
  };
  const other = { key: 'plain', metadataMissing: true, outputs: [], internal: false };
  const internal = { key: 'compute_event', metadataMissing: true, outputs: [], internal: true };
  const internalWithFields = {
    key: 'internal_rich', internal: true, metadataMissing: false,
    outputs: [{ path: 'x', type: 'number' }],
  };
  assert.equal(scriptHasFieldMetadata(available), true);
  assert.equal(scriptHasFieldMetadata(other), false);
  assert.equal(scriptLibraryGroup(available), 'available');
  assert.equal(scriptLibraryGroup(other), 'other');
  assert.equal(scriptLibraryGroup(internal), 'internal');
  assert.equal(scriptLibraryGroup(internalWithFields), 'internal');
  const sorted = sortScriptLibraryOptions([internal, available, other, internalWithFields]);
  assert.deepEqual(sorted.map((item) => item.key), ['gold_spot', 'plain', 'compute_event', 'internal_rich']);
  assert.equal(sorted.some((item) => item.internal), true);
  assert.equal(sortScriptLibraryOptions(null).length, 0);
  const original = [internal, available];
  sortScriptLibraryOptions(original);
  assert.deepEqual(original.map((item) => item.key), ['compute_event', 'gold_spot']);
});

test('mergeGateFieldOptions unions library outputs with this-run scriptFields', () => {
  const merged = mergeGateFieldOptions({
    outputs: [{ path: 'close', type: 'number', label: '收盘价', unit: 'USD', example: 10 }],
    testFields: [
      { path: 'close', type: 'number', example: 12.5 },
      { path: 'name', type: 'string', example: 'XAU' },
    ],
  });
  assert.equal(merged.length, 2);
  const close = merged.find((item) => item.path === 'close');
  const name = merged.find((item) => item.path === 'name');
  assert.equal(close.fromTest, true);
  assert.equal(close.label, '收盘价');
  assert.equal(close.unit, 'USD');
  assert.equal(close.example, 10);
  assert.equal(name.fromTest, true);
  assert.equal(name.type, 'string');
  assert.deepEqual(searchGateFieldOptions(merged, 'name').map((item) => item.path), ['name']);
  assert.deepEqual(listGateFieldPickerOptions(merged, 'name', 'name').map((item) => item.path), ['name', 'close']);
  assert.equal(listGateFieldPickerOptions(merged, 'name', 'name')[0].current, true);
  assert.deepEqual(flattenScriptFields({
    w1: [{ path: 'close', type: 'float', example: 1 }],
    w1dup: [{ path: 'close', type: 'number', example: 2 }],
    w2: [{ path: 'ready', type: 'bool', example: true }],
  }).map((item) => item.path), ['close', 'ready']);
});

test('gate operators converge by field type and keep unknown ops visible', () => {
  assert.equal(scriptOutputType('float'), 'number');
  assert.deepEqual(gateOpsForFieldType('number'), ['gt', 'gte', 'lt', 'lte', 'eq', 'ne', 'between', 'not_between']);
  assert.deepEqual(gateOpsForFieldType('string'), ['eq', 'ne', 'contains']);
  assert.deepEqual(gateOpsForFieldType('bool'), ['truthy']);
  assert.deepEqual(gateOpsForFieldType('unknown'), [...GATE_OPS]);
  assert.equal(defaultGateOpForFieldType('number'), 'gt');
  assert.equal(defaultGateOpForFieldType('string'), 'contains');
  assert.equal(defaultGateOpForFieldType('bool'), 'truthy');
  const stale = resolveGateOps('number', 'contains');
  assert.equal(stale.stale, true);
  assert.ok(stale.ops.includes('contains'));
  assert.ok(stale.ops.includes('gt'));
  assert.equal(resolveGateOps('number', 'gt').stale, false);
  assert.equal(fieldTypeOf('close', [{ path: 'close', type: 'number' }]), 'number');
  assert.equal(fieldTypeOf('missing', [{ path: 'close', type: 'number' }]), 'unknown');
});

test('listGateFieldPickerOptions lists all on open, filters after typed change, and keeps a matching path from collapsing', () => {
  const fields = [
    { path: 'symbol', type: 'string', label: '代码' },
    { path: 'name', type: 'string', label: '名称' },
    { path: 'last', type: 'number', label: '最新价', unit: '元' },
    { path: 'prev_close', type: 'number', label: '昨收' },
    { path: 'change', type: 'number', label: '涨跌' },
    { path: 'change_percent', type: 'number', label: '涨跌幅' },
    { path: 'time', type: 'string', label: '时间' },
    { path: 'source', type: 'string', label: '来源' },
  ];
  const opened = listGateFieldPickerOptions(fields, 'last', 'last');
  assert.deepEqual(opened.map((item) => item.path), [
    'last', 'symbol', 'name', 'prev_close', 'change', 'change_percent', 'time', 'source',
  ]);
  assert.equal(opened[0].current, true);
  assert.equal(opened.filter((item) => item.current).length, 1);
  assert.deepEqual(listGateFieldPickerOptions(fields, 'last', 'last').map((item) => item.path), opened.map((item) => item.path));
  assert.deepEqual(listGateFieldPickerOptions(fields, '', 'last').map((item) => item.path), fields.map((item) => item.path));
  assert.deepEqual(listGateFieldPickerOptions(fields, 'name', 'last').map((item) => item.path), ['name']);
  assert.deepEqual(listGateFieldPickerOptions(fields, 'change', 'last').map((item) => item.path), ['change', 'change_percent']);
  assert.deepEqual(pinCurrentGateFieldOption(fields, 'missing').map((item) => item.path), fields.map((item) => item.path));
  assert.equal(pinCurrentGateFieldOption(fields, 'missing').every((item) => item.current === false), true);
});

test('applyTestFieldToGateData fills path, default op, and keeps compatible values', () => {
  assert.deepEqual(applyTestFieldToGateData({ field: 'old', op: 'eq', value: 8 }, {
    path: 'close', type: 'number', example: 12,
  }), { field: 'close', op: 'gt', value: 8 });
  assert.deepEqual(applyTestFieldToGateData({ field: 'old', op: 'gt', value: 'not-a-number' }, {
    path: 'name', type: 'string',
  }), { field: 'name', op: 'contains', value: 'not-a-number' });
  assert.deepEqual(applyTestFieldToGateData({ field: 'old', op: 'contains', value: 'abc' }, {
    path: 'ready', type: 'bool',
  }), { field: 'ready', op: 'truthy' });
  assert.equal(isGateValueTypeConflict('abc', 'number'), true);
  assert.equal(isGateValueTypeConflict('3.5', 'number'), false);
  assert.equal(isGateValueTypeConflict('', 'number'), false);
});

test('script option labels flip primary/secondary by language and fall back without throwing', () => {
  const t = (language) => (key, values) => translate(key, values, language);
  const quote = normalizeScriptLibrary([{
    scriptKey: 'market_quote',
    title: '实时行情',
    titleEn: 'Market quote',
    description: '拉取行情',
    descriptionEn: 'Fetch quotes',
    outputs: [{ path: 'last', type: 'number', label: '最新价', labelEn: 'Last price', unit: '元' }],
  }])[0];
  assert.equal(quote.labelZh, '实时行情');
  assert.equal(quote.labelEn, 'Market quote');
  assert.equal(quote.note, '拉取行情');
  assert.equal(quote.noteEn, 'Fetch quotes');
  assert.equal(formatScriptOptionLabel(quote, 'zh', t('zh')), '实时行情 Market quote');
  assert.equal(formatScriptOptionLabel(quote, 'en', t('en')), 'Market quote 实时行情');
  assert.deepEqual(scriptPickerDisplay(quote, 'zh'), { primary: '实时行情', secondary: 'Market quote' });
  assert.deepEqual(scriptPickerDisplay(quote, 'en'), { primary: 'Market quote', secondary: '实时行情' });

  const gold = normalizeScriptLibrary([{ scriptKey: 'gold_spot', title: '现货金' }])[0];
  assert.equal(gold.labelEn, '');
  assert.equal(formatScriptOptionLabel(gold, 'zh', t('zh')), '现货金 gold_spot');
  assert.equal(formatScriptOptionLabel(gold, 'en', t('en')), 'gold_spot 现货金');

  const keyOnly = normalizeScriptLibrary([{ scriptKey: 'plain_script' }])[0];
  assert.equal(formatScriptOptionLabel(keyOnly, 'zh'), 'plain_script');
  assert.equal(formatScriptOptionLabel(keyOnly, 'en'), 'plain_script');
});

test('field option labels include bilingual names without path; missing labelEn does not throw', () => {
  const t = (language) => (key, values) => translate(key, values, language);
  const last = {
    path: 'last', type: 'number', label: '最新价', labelEn: 'Last price', unit: '元',
  };
  assert.equal(formatGateFieldOptionLabel(last, 'zh', t('zh')), '最新价 Last price');
  assert.equal(formatGateFieldOptionLabel(last, 'en', t('en')), 'Last price 最新价');
  assert.deepEqual(gateFieldPickerDisplay(last, 'zh'), {
    primary: '最新价', secondary: 'Last price', path: 'last',
  });
  assert.deepEqual(gateFieldPickerDisplay(last, 'en'), {
    primary: 'Last price', secondary: '最新价', path: 'last',
  });

  const close = { path: 'close', type: 'number', label: '收盘价' };
  assert.doesNotThrow(() => formatGateFieldOptionLabel(close, 'en', t('en')));
  assert.equal(formatGateFieldOptionLabel(close, 'zh', t('zh')), '收盘价');
  assert.equal(formatGateFieldOptionLabel(close, 'en', t('en')), '收盘价');
  assert.equal(formatGateFieldOptionLabel({ path: 'flag' }, 'zh'), 'flag');
  assert.deepEqual(searchGateFieldOptions([last], 'last price').map((item) => item.path), ['last']);
});

test('collectGateFieldOptions uses the selected script and merges test fields', () => {
  const scripts = normalizeScriptLibrary([{
    key: 'gold_spot',
    outputs: [{ path: 'close', type: 'number', label: 'Close' }],
  }]);
  const watch = {
    id: 'w1',
    type: 'watch',
    data: { scriptKey: 'gold_spot', field: '', op: '' },
  };
  const options = collectGateFieldOptions({
    node: watch,
    graph: { nodes: [watch], edges: [] },
    scripts,
    scriptFields: { w1: [{ path: 'bid', type: 'number', example: 1 }] },
  });
  assert.deepEqual(options.map((item) => item.path).sort(), ['bid', 'close']);
  assert.equal(options.find((item) => item.path === 'bid').fromTest, true);
  const gate = { id: 'g1', type: 'gate', data: { field: '', op: '' } };
  const scriptNode = { id: 's1', type: 'data_script', data: { scriptKey: 'gold_spot' } };
  const fromUpstream = collectGateFieldOptions({
    node: gate,
    graph: { nodes: [scriptNode, gate], edges: [{ source: 's1', target: 'g1' }] },
    scripts,
    scriptFields: {},
  });
  assert.deepEqual(fromUpstream.map((item) => item.path), ['close']);
  assert.deepEqual(collectGateFieldOptions({
    node: gate, graph: { nodes: [gate], edges: [] }, scripts, scriptFields: {},
  }), []);
});

test('output role defaults to threshold and keeps base/state/meta plus state options', () => {
  const scripts = normalizeScriptLibrary([{
    key: 'tech_snapshot',
    outputs: [
      { path: 'last', type: 'number', label: '最新价' },
      { path: 'ma20', type: 'number', label: '二十日均线', role: 'base' },
      {
        path: 'price_vs_ma20', type: 'string', label: '价格相对MA20', role: 'state',
        options: [
          { value: 'below', label: '低于 MA20', labelEn: 'Below MA20' },
          { value: 'above', label: '高于 MA20', labelEn: 'Above MA20' },
        ],
      },
      { path: 'as_of', type: 'string', label: '时间', role: 'meta' },
      { path: 'weird', type: 'number', role: 'unknown-role' },
    ],
  }])[0];
  assert.equal(scriptOutputRole(scripts.outputs.find((item) => item.path === 'last')), 'threshold');
  assert.equal(isBaseField(scripts.outputs.find((item) => item.path === 'ma20')), true);
  assert.equal(isStateField(scripts.outputs.find((item) => item.path === 'price_vs_ma20')), true);
  assert.equal(isMetaField(scripts.outputs.find((item) => item.path === 'as_of')), true);
  assert.equal(scriptOutputRole(scripts.outputs.find((item) => item.path === 'weird')), 'threshold');
  const state = scripts.outputs.find((item) => item.path === 'price_vs_ma20');
  assert.deepEqual(state.options.map((item) => item.value), ['below', 'above']);
  assert.equal(stateOptionLabel(state, 'below', 'zh'), '低于 MA20');
  assert.equal(stateOptionLabel(state, 'below', 'en'), 'Below MA20');
  assert.deepEqual(baseFieldOptions(scripts.outputs).map((item) => item.path), ['ma20']);
  assert.deepEqual(selectableGateFieldOptions(scripts.outputs).map((item) => item.path), [
    'last', 'ma20', 'price_vs_ma20', 'weird',
  ]);
  assert.deepEqual(selectableGateFieldOptions(scripts.outputs, 'as_of').map((item) => item.path), [
    'last', 'ma20', 'price_vs_ma20', 'as_of', 'weird',
  ]);
  assert.ok(!listGateFieldPickerOptions(scripts.outputs, 'last', 'last').some((item) => item.path === 'as_of'));
  assert.deepEqual(gateOpsForField(state, 'gt'), { ops: ['eq', 'ne', 'gt'], stale: true });
  assert.deepEqual(gateOpsForField(state, 'eq'), { ops: ['eq', 'ne'], stale: false });
});

test('compareField is a first-class condition and describeCondition speaks human labels', () => {
  const t = (key, values) => translate(key, values, 'zh');
  const en = (key, values) => translate(key, values, 'en');
  assert.deepEqual(normalizeGateData({
    field: ' last ', op: 'lt', value: 70, compareField: ' ma20 ',
  }), { field: 'last', op: 'lt', compareField: 'ma20', onMiss: GATE_ON_MISS });
  assert.equal(hasGateValue({ op: 'lt', compareField: 'ma20' }), true);
  assert.equal(hasGateValue({ op: 'lt', value: '' }), false);
  assert.equal(normalizeWatchData({
    scriptKey: 'tech', field: 'last', op: 'lt', value: 1, compare_field: 'ma20',
  }).compareField, 'ma20');
  assert.equal(normalizeWatchData({
    scriptKey: 'tech', field: 'last', op: 'lt', value: 1, compare_field: 'ma20',
  }).value, undefined);
  assert.deepEqual(rewriteBaseFieldAsLastCompare('ma20'), {
    field: 'last', op: 'lt', compareField: 'ma20',
  });
  assert.deepEqual(applyBaseFieldRewrite({ field: 'ma20', op: 'gt', value: 10 }, 'ma20'), {
    field: 'last', op: 'lt', compareField: 'ma20',
  });
  assert.equal(applyCompareMode({ field: 'last', op: 'lt', compareField: 'ma20' }, 'fixed').compareField, undefined);
  assert.equal(applyCompareMode({ field: 'last', op: 'lt', value: 70 }, 'field', 'ma20').value, undefined);
  assert.equal(applyCompareMode({ field: 'last', op: 'lt', value: 70 }, 'field', 'ma20').compareField, 'ma20');

  const fields = normalizeScriptLibrary([{
    key: 'tech_snapshot',
    outputs: [
      { path: 'last', type: 'number', label: '现价', labelEn: 'Last' },
      { path: 'ma20', type: 'number', label: 'ma20', role: 'base' },
      { path: 'RSI14', type: 'number', label: 'RSI14', role: 'threshold' },
      {
        path: 'price_vs_ma20', type: 'string', label: '价格相对MA20', labelEn: 'Price vs MA20',
        role: 'state',
        options: [{ value: 'below', label: '低于 MA20', labelEn: 'Below MA20' }],
      },
    ],
  }])[0].outputs;
  assert.equal(fieldSubjectLabel(fields[0], 'zh'), '现价');
  assert.equal(fieldSubjectLabel(fields[0], 'en'), 'Last');
  assert.equal(gateFieldPickerEcho('last', fields, 'zh'), '现价');
  assert.equal(gateFieldPickerEcho('last', fields, 'en'), 'Last');
  assert.equal(gateFieldPickerEcho('custom.path', fields, 'zh'), 'custom.path');
  assert.equal(describeCondition({ field: 'last', op: 'lt', compareField: 'ma20' }, fields, t, 'zh'), '当 现价 低于 ma20 时命中');
  assert.equal(describeCondition({ field: 'RSI14', op: 'gt', value: 70 }, fields, t, 'zh'), '当 RSI14 大于 70 时命中');
  assert.equal(
    describeCondition({ field: 'price_vs_ma20', op: 'eq', value: 'below' }, fields, t, 'zh'),
    '当 价格相对MA20 等于 低于 MA20 时命中',
  );
  assert.match(describeCondition({ field: 'last', op: 'lt', compareField: 'ma20' }, fields, en, 'en'), /Hits when/);
  assert.equal(describeCondition({ field: '' }, fields, t, 'zh'), '');
});

test('describeCondition uses placeholders when value or compareField is missing', () => {
  const t = (key, values) => translate(key, values, 'zh');
  const en = (key, values) => translate(key, values, 'en');
  const fields = normalizeScriptLibrary([{
    key: 'tech_snapshot',
    outputs: [
      { path: 'last', type: 'number', label: '现价', labelEn: 'Last' },
      { path: 'ma20', type: 'number', label: 'ma20', role: 'base' },
      {
        path: 'price_vs_ma20', type: 'string', label: '价格相对MA20', labelEn: 'Price vs MA20',
        role: 'state',
        options: [{ value: 'below', label: '低于 MA20', labelEn: 'Below MA20' }],
      },
    ],
  }])[0].outputs;
  assert.equal(
    describeCondition({ field: 'last', op: 'lt', value: '' }, fields, t, 'zh'),
    '当 现价 小于 （未填） 时命中',
  );
  assert.equal(
    describeCondition({ field: 'price_vs_ma20', op: 'eq' }, fields, t, 'zh'),
    '当 价格相对MA20 等于 （未选） 时命中',
  );
  assert.equal(
    describeCondition({ field: 'last', op: 'lt', compareField: '' }, fields, t, 'zh'),
    '当 现价 低于 （未选基准） 时命中',
  );
  assert.equal(
    describeCondition({ field: 'last', op: 'lt', value: '' }, fields, en, 'en'),
    'Hits when Last Less than (not set)',
  );
  assert.equal(
    describeCondition({ field: 'price_vs_ma20', op: 'eq' }, fields, en, 'en'),
    'Hits when Price vs MA20 Equal (not chosen)',
  );
  assert.equal(
    describeCondition({ field: 'last', op: 'lt', compareField: '' }, fields, en, 'en'),
    'Hits when Last below (baseline not chosen)',
  );
});
