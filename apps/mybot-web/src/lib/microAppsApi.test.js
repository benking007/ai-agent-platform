import assert from 'node:assert/strict';
import test from 'node:test';
import { microAppsApi, microHasVersion, microIsGenerating, microPassed, microShareUrl } from './microAppsApi.js';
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

test('generation failures use bilingual product copy instead of exposing error codes or private traces', () => {
  for (const language of ['zh', 'en']) {
    const copy = microCopy(language);
    for (const code of ['generation_failed', 'browser_unavailable', 'insufficient_points', 'self_test_failed', 'generation_timeout', 'generation_interrupted', 'token_budget_exceeded', 'context_budget_exceeded', 'generation_budget_exceeded', 'model_usage_unavailable']) {
      assert.ok(microErrorMessage(code, copy).length > 10);
      assert.ok(!microErrorMessage(code, copy).includes(code));
    }
    assert.equal(microErrorMessage('private stack containing token', copy), copy.errors.generation_failed);
  }
});
