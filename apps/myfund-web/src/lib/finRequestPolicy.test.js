import test from 'node:test';
import assert from 'node:assert/strict';
import { DATA_INTERFACES } from '../data/dataInterfaces.js';
import { WORKFLOW_NODE_CONTRACT as CONTRACT } from './workflowContract.js';
import {
  FIN_DENY_SEGMENTS, FIN_PATH_PREFIX, FIN_POST_ALLOW_EXACT, FIN_POST_ALLOW_PREFIXES, FIN_VIOLATION_CODES,
  WORKFLOW_DATA_INTERFACES, bindFinPathTemplate, finPathHasTraversal, finRequestPolicyViolation,
  finRequestRunnableViolation, isInferablePathParam, pathTemplateParams,
} from './finRequestPolicy.js';

test('policy constants derive from the contract data_api section', () => {
  assert.equal(FIN_PATH_PREFIX, CONTRACT.data_api.path_prefix);
  assert.deepEqual([...FIN_DENY_SEGMENTS], CONTRACT.data_api.deny_segments);
  assert.deepEqual([...FIN_POST_ALLOW_EXACT], CONTRACT.data_api.post_allow_exact);
  assert.deepEqual([...FIN_POST_ALLOW_PREFIXES], CONTRACT.data_api.post_allow_prefixes);
  assert.deepEqual([...FIN_VIOLATION_CODES], ['prefix', 'traversal', 'template', 'segment', 'normalize', 'deny', 'post']);
});

test('GET data-plane paths pass; ops families, traversal and foreign prefixes are rejected', () => {
  for (const path of [
    '/api/v1/aspd/announcements', '/api/v1/findata/stock/daily', '/api/v1/kline/stock/600519.SH',
    '/api/v1/industry-leaders/by-stock/600519', '/api/v1/sentiment/report/download/2026-09-16.pdf',
  ]) assert.equal(finRequestPolicyViolation(path, 'GET'), null, path);
  const rejected = {
    '/api/../api/v1/admin/stats/reset': 'prefix',
    '/api/v1/../cron/tasks/5/run': 'traversal',
    '/api/v1//composite/a-share-overview': 'traversal',
    '/api/v1/composite/a-share-overview/': 'segment',
    '/api/v1/composite/a-share-overview?x=1': 'traversal',
    '/api/v1/composite/a share': 'traversal',
    '/api/v1/composite/%2e%2e/admin': 'segment',
    '/api/v1/kline/stock/{code}': 'template',
    '/api/v1/cron/tasks': 'deny',
    '/api/v1/admin/stats': 'deny',
    '/flash/latest': 'prefix',
    '/onepage': 'prefix',
    'https://evil.example/api/v1/x': 'prefix',
    '': 'prefix',
  };
  for (const [path, code] of Object.entries(rejected)) assert.equal(finRequestPolicyViolation(path, 'GET'), code, path);
  assert.equal(finPathHasTraversal('/api/v1/kline/stock/{code}'), false);
  assert.equal(finPathHasTraversal('/api/v1//x'), true);
});

test('POST is allowlisted only', () => {
  for (const path of CONTRACT.data_api.post_allow_exact) assert.equal(finRequestPolicyViolation(path, 'POST'), null, path);
  assert.equal(finRequestPolicyViolation('/api/v1/qieman/tools/fund_detail', 'POST'), null);
  for (const path of ['/api/v1/sentiment/refresh', '/api/v1/paper-trade/runs/execute', '/api/v1/findata/raw/p_delete', '/api/v1/quote']) {
    assert.equal(finRequestPolicyViolation(path, 'POST'), 'post', path);
  }
});

test('templates are bindable only as whole {name} / {name:conv} segments', () => {
  assert.deepEqual(pathTemplateParams('/api/v1/sources/{source_id}/item/{item_id}'), ['source_id', 'item_id']);
  assert.deepEqual(pathTemplateParams('/flash/{flash_id:int}'), ['flash_id']);
  assert.deepEqual(pathTemplateParams('/api/v1/findata/stock/daily'), []);
  for (const path of ['/api/v1/x/{a}b', '/api/v1/x/{A}', '/api/v1/x/{a-b}', '/api/v1/x/{}']) {
    assert.deepEqual(pathTemplateParams(path), [], path);
    assert.equal(finRequestRunnableViolation(path), 'template', path);
  }
});

test('the runnable face probes bindable templates with the request method', () => {
  assert.equal(finRequestRunnableViolation('/api/v1/kline/stock/{code}'), null);
  assert.equal(finRequestRunnableViolation('/api/v1/qieman/tools/{tool_name}', 'POST'), null);
  assert.equal(finRequestRunnableViolation('/api/v1/paper-trade/positions/{position_id}/close', 'POST'), 'post');
  assert.equal(finRequestRunnableViolation('/flash/{flash_id:int}'), 'prefix');
  assert.equal(finRequestRunnableViolation('/api/v1/cron/tasks/{task_id}'), 'deny');
});

test('bindFinPathTemplate mirrors the backend binder', () => {
  assert.deepEqual(bindFinPathTemplate('/api/v1/findata/stock/daily', { x: 1 }), {
    path: '/api/v1/findata/stock/daily', template: '/api/v1/findata/stock/daily', bound: {}, missing: [], invalid: [],
  });
  assert.deepEqual(
    bindFinPathTemplate('/api/v1/sources/{source_id}/item/{item_id}', { source_id: 'tushare_finance', item_id: 42, limit: 5 }),
    {
      path: '/api/v1/sources/tushare_finance/item/42', template: '/api/v1/sources/{source_id}/item/{item_id}',
      bound: { source_id: 'tushare_finance', item_id: '42' }, missing: [], invalid: [],
    },
  );
  const missing = bindFinPathTemplate('/api/v1/sources/{source_id}/item/{item_id}', { source_id: 'tushare' });
  assert.equal(missing.path, '');
  assert.deepEqual(missing.missing, ['item_id']);
  for (const bad of ['../admin', 'a/b', 'a b', 'x?y', true, ['x'], { k: 1 }]) {
    const bound = bindFinPathTemplate('/api/v1/kline/stock/{code}', { code: bad });
    assert.equal(bound.path, '', String(bad));
    assert.deepEqual(bound.invalid, ['code'], String(bad));
  }
  for (const empty of ['', '   ', null, undefined]) {
    assert.deepEqual(bindFinPathTemplate('/api/v1/kline/stock/{code}', { code: empty }).missing, ['code'], String(empty));
  }
  assert.deepEqual(bindFinPathTemplate('/api/v1/kline/stock/{code}', null).missing, ['code']);
});

test('inferable path params come from the contract', () => {
  for (const name of [...CONTRACT.data_api.path_param_inference.security, ...CONTRACT.data_api.path_param_inference.date]) {
    assert.equal(isInferablePathParam(name), true, name);
  }
  for (const name of ['source_id', 'leader_id', 'tool_name', 'filename', 'item_id']) assert.equal(isInferablePathParam(name), false, name);
});

test('the workflow-visible catalog is exactly the runnable subset of the fin-data inventory', () => {
  assert.ok(WORKFLOW_DATA_INTERFACES.length > 400);
  assert.ok(WORKFLOW_DATA_INTERFACES.length < DATA_INTERFACES.length);
  assert.deepEqual(
    WORKFLOW_DATA_INTERFACES,
    DATA_INTERFACES.filter((item) => finRequestRunnableViolation(item.path, item.method) === null),
  );
  const hidden = DATA_INTERFACES.filter((item) => !WORKFLOW_DATA_INTERFACES.includes(item));
  assert.ok(hidden.every((item) => !item.path.startsWith('/api/v1/') || item.method === 'POST'
    || FIN_DENY_SEGMENTS.has(item.path.split('/')[3])));
  // The decision recorded in ADR-0002: /flash/*, /onepage and write-style POSTs are off the canvas.
  for (const key of ['api_latest', 'onepage_page', 'sentiment_refresh', 'tushare_raw_p_save', 'api_paper_trade_close_position']) {
    assert.ok(DATA_INTERFACES.some((item) => item.key === key), key);
    assert.ok(!WORKFLOW_DATA_INTERFACES.some((item) => item.key === key), key);
  }
  // Bindable templates stay selectable; their slots show up as declared params.
  for (const key of ['kline_stock', 'api_score_stock', 'api_source_latest', 'api_qieman_call_tool']) {
    assert.ok(WORKFLOW_DATA_INTERFACES.some((item) => item.key === key), key);
  }
  assert.ok(Object.isFrozen(WORKFLOW_DATA_INTERFACES));
});
