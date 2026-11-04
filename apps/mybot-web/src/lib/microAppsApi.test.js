import assert from 'node:assert/strict';
import test from 'node:test';
import { microAppsApi, microGenerationBody, microHasVersion, microIsGenerating, microPassed, microRunIsContinue, microShareUrl } from './microAppsApi.js';
import { microCopy, microErrorMessage } from '../features/microResearch/copy.js';

async function withFetch(handler, run) {
  const originalFetch = globalThis.fetch;
  const originalStorage = globalThis.localStorage;
  const calls = [];
  globalThis.localStorage = { getItem: () => 'private-account-token' };
  globalThis.fetch = async (url, options = {}) => { calls.push({ url, options }); return handler(url, options); };
  try { await run(calls); }
  finally { globalThis.fetch = originalFetch; if (originalStorage === undefined) delete globalThis.localStorage; else globalThis.localStorage = originalStorage; }
}

test('micro owner API keeps generation, saved version and bridge data endpoints distinct', async () => {
  await withFetch(() => Response.json({ ok: true }), async (calls) => {
    await microAppsApi.create({ title: 'Panel', prompt: 'Compare banks', bot_id: 2 });
    await microAppsApi.generate('a', { prompt: 'Compare banks' });
    await microAppsApi.run('a', 'r');
    await microAppsApi.save('a', 'r');
    await microAppsApi.runtime('a');
    await microAppsApi.data('a', { method: 'quote', params: { symbol: '600036', market: 'CN' } });
    await microAppsApi.revoke('a');
    assert.deepEqual(calls.map((call) => [call.url, call.options.method]), [
      ['/api/mybot/micro-apps', 'POST'], ['/api/mybot/micro-apps/a/generate', 'POST'], ['/api/mybot/micro-apps/a/runs/r', 'GET'],
      ['/api/mybot/micro-apps/a/save', 'POST'], ['/api/mybot/micro-apps/a/runtime', 'GET'], ['/api/mybot/micro-apps/a/data', 'POST'], ['/api/mybot/micro-apps/a/share', 'DELETE'],
    ]);
    assert.ok(calls.every((call) => call.options.headers.Authorization === 'Bearer private-account-token'));
    assert.deepEqual(JSON.parse(calls[3].options.body), { run_id: 'r' });
  });
});

test('edit history uses the owner API and sends its pagination cursor', async () => {
  await withFetch(() => Response.json({ items: [], next_before_version: null }), async (calls) => {
    const { signal } = new AbortController();
    await microAppsApi.history('app-1', { limit: 5, signal });
    await microAppsApi.history('app-1', { beforeVersion: 7, limit: 5, signal });
    assert.deepEqual(calls.map(({ url }) => url), [
      '/api/mybot/micro-apps/app-1/history?limit=5',
      '/api/mybot/micro-apps/app-1/history?before_version=7&limit=5',
    ]);
    for (const { options } of calls) {
      assert.equal(options.method, 'GET');
      assert.equal(options.headers.Authorization, 'Bearer private-account-token');
      assert.equal(options.signal, signal);
    }
  });
});

test('anonymous micro runtime and data calls never attach visitor auth or cookies', async () => {
  await withFetch(() => Response.json({ title: 'Public', data: { price: 2.5 } }), async (calls) => {
    const controller = new AbortController();
    await microAppsApi.publicRuntime('share-token', { signal: controller.signal });
    await microAppsApi.publicData('share-token', { method: 'quote', params: { symbol: 'AAPL', market: 'US' } });
    assert.equal(calls[0].url, '/api/public/micro-apps/share-token');
    assert.equal(calls[1].url, '/api/public/micro-apps/share-token/data');
    for (const { options } of calls) {
      assert.equal(options.headers.Authorization, undefined);
      assert.equal(options.credentials, 'omit'); assert.equal(options.cache, 'no-store'); assert.equal(options.referrerPolicy, 'no-referrer');
    }
    assert.equal(calls[0].options.signal, controller.signal);
    await assert.rejects(microAppsApi.publicRuntime('../private'), (error) => error.status === 404);
    assert.equal(calls.length, 2);
  });
});

test('public errors do not expose backend traces; links cannot escape the product origin', async () => {
  await withFetch(() => new Response('database secret trace', { status: 410 }), async () => {
    await assert.rejects(microAppsApi.publicRuntime('safe'), (error) => error.status === 410 && !error.message.includes('secret'));
  });
  assert.equal(microShareUrl({ share_path: '/micro-share/token' }, 'https://invstbot.ai'), 'https://invstbot.ai/micro-share/token');
  for (const share_path of ['//evil.test', 'https://evil.test', '/micro-share/../private', '/micro-share/token?x=secret', '/api/private']) assert.equal(microShareUrl({ share_path }, 'https://invstbot.ai'), '');
  assert.equal(microShareUrl({ share_path: '/micro-share/token' }, 'javascript:alert(1)'), '');
});

test('draft and failed states cannot be mistaken for a passing run or a saved app', () => {
  assert.equal(microPassed({ status: 'failed', self_test: { status: 'passed' } }), false);
  assert.equal(microPassed({ status: 'passed' }), true);
  assert.equal(microHasVersion({ latest_run: { status: 'passed' }, latest_version: 0 }), false);
  assert.equal(microHasVersion({ latest_version: 1 }), true);
  assert.equal(microIsGenerating({ status: 'queued' }), true);
  assert.equal(microPassed({ status: 'published' }), false);
});

test('continue edit submits an instruction for the same app and does not look like a new create', async () => {
  await withFetch(() => Response.json({ run: { id: 'r', status: 'queued' } }), async (calls) => {
    const body = microGenerationBody('  增加市净率  ', { continueEdit: true });
    assert.deepEqual(body, { instruction: '增加市净率' });
    await microAppsApi.generate('app-1', body);
    assert.equal(calls.length, 1);
    assert.equal(calls[0].url, '/api/mybot/micro-apps/app-1/generate');
    assert.equal(calls[0].options.method, 'POST');
    assert.deepEqual(JSON.parse(calls[0].options.body), { instruction: '增加市净率' });
    assert.equal(calls[0].options.body.includes('prompt'), false);
  });
  assert.equal(microGenerationBody('   ', { continueEdit: true }), null);
  assert.deepEqual(microGenerationBody('  重做  '), { prompt: '重做' });
  assert.equal(microRunIsContinue({ status: 'queued', progress: [{ stage: 'prepare', mode: 'continue', base_version: 2 }] }), true);
  assert.equal(microRunIsContinue({ status: 'queued', progress: [{ stage: 'prepare' }] }), false);
  assert.equal(microRunIsContinue({ status: 'failed' }), false);
});

test('modify copy stays distinct from create and regenerate', () => {
  const zh = microCopy('zh');
  const en = microCopy('en');
  assert.equal(zh.modify, '修改');
  assert.notEqual(zh.modifyTitle, zh.editTitle);
  assert.notEqual(zh.modifyTitle, zh.regenerateTitle);
  assert.equal(zh.modifySubmit, '交给 Bot 修改');
  assert.match(zh.modifyHelp, /已保存的代码/);
  assert.match(zh.modifyHelp, /保留与本次要求无关/);
  assert.equal(en.modify, 'Modify');
  assert.match(en.modifyHelp, /saved code/i);
  assert.match(en.modifyHelp, /preserves everything unrelated/i);
});

test('generation failures use bilingual product copy instead of exposing error codes or private traces', () => {
  for (const language of ['zh', 'en']) {
    const copy = microCopy(language);
    for (const code of ['generation_failed', 'browser_unavailable', 'insufficient_points', 'self_test_failed', 'generation_timeout', 'generation_interrupted', 'token_budget_exceeded', 'context_budget_exceeded', 'generation_budget_exceeded', 'model_usage_unavailable', 'no_changes']) {
      assert.ok(microErrorMessage(code, copy).length > 10);
      assert.ok(!microErrorMessage(code, copy).includes(code));
    }
    assert.equal(microErrorMessage('private stack containing token', copy), copy.errors.generation_failed);
  }
});
