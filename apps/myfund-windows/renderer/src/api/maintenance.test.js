import { describe, it, beforeEach, afterEach } from 'node:test';
import assert from 'node:assert/strict';
import {
  apiFetch,
  ApiError,
  isMaintenanceDetail,
  setMaintenanceHandler,
  resetMaintenanceHandlerForTests,
} from './client.js';

describe('isMaintenanceDetail', () => {
  it('matches string detail containing 维护', () => {
    assert.equal(isMaintenanceDetail({ detail: '系统维护中' }), true);
    assert.equal(isMaintenanceDetail({ detail: '服务正在维护升级' }), true);
  });

  it('matches FastAPI array detail', () => {
    assert.equal(isMaintenanceDetail({ detail: [{ msg: '维护窗口' }] }), true);
    assert.equal(isMaintenanceDetail({ detail: ['系统维护'] }), true);
  });

  it('rejects missing or unrelated detail', () => {
    assert.equal(isMaintenanceDetail(null), false);
    assert.equal(isMaintenanceDetail({ detail: 'upstream unavailable' }), false);
    assert.equal(isMaintenanceDetail({ message: '系统维护中' }), false);
    assert.equal(isMaintenanceDetail({}), false);
  });
});

describe('apiFetch maintenance 503', () => {
  const originalFetch = globalThis.fetch;

  beforeEach(() => {
    resetMaintenanceHandlerForTests();
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
    resetMaintenanceHandlerForTests();
  });

  function mockJson(status, body) {
    globalThis.fetch = async () => ({
      ok: status >= 200 && status < 300,
      status,
      json: async () => body,
      text: async () => JSON.stringify(body),
    });
  }

  it('calls handler when 503 detail contains 维护, then throws ApiError', async () => {
    mockJson(503, { detail: '系统维护中' });
    let called = 0;
    setMaintenanceHandler(() => {
      called += 1;
    });
    await assert.rejects(
      () => apiFetch('/health', { auth: false }),
      (err) => err instanceof ApiError && err.status === 503 && /维护/.test(err.message),
    );
    assert.equal(called, 1);
  });

  it('does not call handler for 503 without 维护', async () => {
    mockJson(503, { detail: 'upstream unavailable' });
    let called = 0;
    setMaintenanceHandler(() => {
      called += 1;
    });
    await assert.rejects(() => apiFetch('/x', { auth: false }), ApiError);
    assert.equal(called, 0);
  });

  it('does not call handler for non-503 even if detail mentions 维护', async () => {
    mockJson(500, { detail: '系统维护中' });
    let called = 0;
    setMaintenanceHandler(() => {
      called += 1;
    });
    await assert.rejects(() => apiFetch('/x', { auth: false }), ApiError);
    assert.equal(called, 0);
  });

  it('defaults to no-op handler', async () => {
    mockJson(503, { detail: '维护' });
    await assert.rejects(() => apiFetch('/health', { auth: false }), ApiError);
  });
});
