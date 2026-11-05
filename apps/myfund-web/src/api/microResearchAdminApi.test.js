import { afterEach, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { ApiError, microResearchAdminApi } from './client.js';

describe('microResearchAdminApi', () => {
  const originalFetch = globalThis.fetch;
  const originalLocalStorage = globalThis.localStorage;

  afterEach(() => {
    globalThis.fetch = originalFetch;
    if (originalLocalStorage === undefined) delete globalThis.localStorage;
    else globalThis.localStorage = originalLocalStorage;
  });

  function captureRequests(response) {
    const requests = [];
    globalThis.localStorage = { getItem: () => 'admin-test-token' };
    globalThis.fetch = async (url, options) => {
      requests.push({ url, options });
      return { ok: true, status: 200, text: async () => JSON.stringify(response) };
    };
    return requests;
  }

  it('loads and sparsely saves through its own authenticated GET/PUT endpoint', async () => {
    const document = { config: { max_calls: 150 }, defaults: {}, bounds: {}, source: 'db' };
    const requests = captureRequests(document);
    assert.deepEqual(await microResearchAdminApi.get(), document);
    assert.deepEqual(await microResearchAdminApi.update({ max_calls: 180, max_seconds: 5400 }), document);
    assert.deepEqual(requests.map(({ url }) => url), [
      '/api/admin/micro-research-config', '/api/admin/micro-research-config',
    ]);
    assert.equal(requests[0].options.method, 'GET');
    assert.equal(requests[0].options.headers.Authorization, 'Bearer admin-test-token');
    assert.equal(requests[1].options.method, 'PUT');
    assert.deepEqual(JSON.parse(requests[1].options.body), { max_calls: 180, max_seconds: 5400 });
  });

  it('preserves backend permission, validation, and unavailable-store errors', async () => {
    captureRequests({});
    for (const status of [403, 422, 503]) {
      globalThis.fetch = async () => ({
        ok: false, status, json: async () => ({ detail: `budget error ${status}` }),
      });
      await assert.rejects(microResearchAdminApi.update({ max_calls: 200 }), (error) => {
        assert.ok(error instanceof ApiError);
        assert.equal(error.status, status);
        assert.equal(error.message, `budget error ${status}`);
        return true;
      });
    }
  });

  it('reads and updates visual policy independently without mixing numeric budget fields', async () => {
    const document = { config: { vision_mode: 'required' }, defaults: { vision_mode: 'advisory' } };
    const requests = captureRequests(document);
    await microResearchAdminApi.getQuality();
    assert.deepEqual(await microResearchAdminApi.updateQuality({ vision_mode: 'required' }), document);
    assert.deepEqual(requests.map(({ url }) => url), ['/api/admin/micro-research-config/quality', '/api/admin/micro-research-config/quality']);
    assert.equal(requests[0].options.method, 'GET');
    assert.equal(requests[1].options.method, 'PUT');
    assert.deepEqual(JSON.parse(requests[1].options.body), { vision_mode: 'required' });
    assert.equal(requests[1].options.headers.Authorization, 'Bearer admin-test-token');
  });
});
