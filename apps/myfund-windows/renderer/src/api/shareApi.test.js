import { afterEach, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { ApiError } from './client.js';
import { shareApi } from './shareApi.js';

describe('shareApi.publicGet', () => {
  const originalFetch = globalThis.fetch;
  const originalLocalStorage = globalThis.localStorage;

  afterEach(() => {
    globalThis.fetch = originalFetch;
    if (originalLocalStorage === undefined) delete globalThis.localStorage;
    else globalThis.localStorage = originalLocalStorage;
  });

  function mockFetch(handler) {
    const requests = [];
    globalThis.localStorage = {
      getItem: (key) => (key === 'myfund_token' ? 'should-not-be-sent' : null),
    };
    globalThis.fetch = async (url, options) => {
      requests.push({ url, options });
      return handler(url, options);
    };
    return requests;
  }

  it('GETs /api/public/share/{token} without Authorization', async () => {
    const requests = mockFetch(async () => ({
      ok: true,
      status: 200,
      text: async () => JSON.stringify({
        token: 'abc',
        title: 'demo',
        created_at: '2026-09-09T00:00:00Z',
        session_id: 's1',
        messages: [{ role: 'user', content: 'hi' }],
      }),
    }));

    const data = await shareApi.publicGet('abc/def');
    assert.equal(requests.length, 1);
    assert.equal(requests[0].url, '/api/public/share/abc%2Fdef');
    assert.equal(requests[0].options.method, 'GET');
    assert.equal(requests[0].options.headers?.Authorization, undefined);
    assert.equal(data.title, 'demo');
    assert.equal(data.messages[0].content, 'hi');
  });

  it('rejects empty tokens as 404 without fetching', async () => {
    const requests = mockFetch(async () => {
      throw new Error('should not fetch');
    });
    await assert.rejects(
      () => shareApi.publicGet('  '),
      (err) => err instanceof ApiError
        && err.status === 404
        && err.data?.detail === 'share_not_found_or_closed',
    );
    assert.equal(requests.length, 0);
  });

  it('surfaces 404 share_not_found_or_closed', async () => {
    mockFetch(async () => ({
      ok: false,
      status: 404,
      json: async () => ({ detail: 'share_not_found_or_closed' }),
      text: async () => JSON.stringify({ detail: 'share_not_found_or_closed' }),
    }));
    await assert.rejects(
      () => shareApi.publicGet('missing'),
      (err) => err instanceof ApiError
        && err.status === 404
        && err.data?.detail === 'share_not_found_or_closed',
    );
  });
});
