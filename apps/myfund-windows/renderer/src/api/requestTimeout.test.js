import { afterEach, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { apiFetch, ApiError, artifactsApi } from './client.js';

describe('apiFetch timeout and cancellation', () => {
  const originalFetch = globalThis.fetch;
  const originalLocalStorage = globalThis.localStorage;

  afterEach(() => {
    globalThis.fetch = originalFetch;
    if (originalLocalStorage === undefined) delete globalThis.localStorage;
    else globalThis.localStorage = originalLocalStorage;
  });

  function neverCompletesUntilAborted() {
    globalThis.fetch = async (_url, options) => new Promise((_resolve, reject) => {
      options.signal.addEventListener('abort', () => {
        reject(new DOMException('Aborted', 'AbortError'));
      }, { once: true });
    });
  }

  it('turns a hung request into an actionable timeout error', async () => {
    neverCompletesUntilAborted();

    await assert.rejects(
      () => apiFetch('/slow', { auth: false, timeoutMs: 10 }),
      (error) => error instanceof ApiError
        && error.data?.code === 'request_timeout'
        && /超时/.test(error.message),
    );
  });

  it('distinguishes caller cancellation from a network failure', async () => {
    neverCompletesUntilAborted();
    const controller = new AbortController();
    const pending = apiFetch('/cancelled', { auth: false, signal: controller.signal });
    controller.abort();

    await assert.rejects(
      () => pending,
      (error) => error instanceof ApiError
        && error.data?.code === 'request_aborted'
        && /取消/.test(error.message),
    );
  });

  it('cleans up timeout state after a successful response', async () => {
    let receivedSignal = null;
    globalThis.fetch = async (_url, options) => {
      receivedSignal = options.signal;
      return {
        ok: true,
        status: 200,
        text: async () => '{"ok":true}',
      };
    };

    const result = await apiFetch('/fast', { auth: false, timeoutMs: 10 });
    assert.deepEqual(result, { ok: true });
    await new Promise((resolve) => setTimeout(resolve, 20));
    assert.equal(receivedSignal.aborted, false);
  });

  it('loads artifact bytes with an Authorization header instead of a query token', async () => {
    globalThis.localStorage = {
      getItem: (key) => (key === 'myfund_token' ? 'private-token' : null),
    };
    let requestUrl = '';
    let requestOptions = null;
    globalThis.fetch = async (url, options) => {
      requestUrl = url;
      requestOptions = options;
      return {
        ok: true,
        status: 200,
        blob: async () => new Blob(['report']),
      };
    };

    const blob = await artifactsApi.fetchBlob('reports/a b.html');
    assert.equal(await blob.text(), 'report');
    assert.match(requestUrl, /path=reports%2Fa%20b\.html$/);
    assert.doesNotMatch(requestUrl, /token=/);
    assert.equal(requestOptions.headers.Authorization, 'Bearer private-token');
  });
});
