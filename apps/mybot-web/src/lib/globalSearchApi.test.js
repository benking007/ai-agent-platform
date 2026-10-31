import test from 'node:test';
import assert from 'node:assert/strict';
import { searchApi } from '../searchApi.js';

test('global search requests server-owned collections with encoded literals and paging', async () => {
  const previous = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url, options) => { calls.push({ url, options }); return new Response(JSON.stringify({ groups: {} }), { status: 200 }); };
  try {
    const controller = new AbortController();
    await searchApi.search({ query: '  黄金 %_ /ETF  ', kind: 'analysis', offset: 24, signal: controller.signal });
    const url = new URL(calls[0].url, 'https://local.test');
    assert.equal(url.pathname, '/api/mybot-search');
    assert.equal(url.searchParams.get('q'), '黄金 %_ /ETF');
    assert.equal(url.searchParams.get('kind'), 'analysis');
    assert.equal(url.searchParams.get('offset'), '24');
    assert.equal(url.searchParams.get('limit'), '12');
    assert.equal(calls[0].options.signal, controller.signal);
  } finally { globalThis.fetch = previous; }
});

test('analysis retrieval has no source session or expert URLs and propagates abort', async () => {
  const previous = globalThis.fetch;
  globalThis.fetch = async (url, options) => {
    assert.equal(url, '/api/mybot-search/analysis/609');
    assert.equal(options.signal.aborted, true);
    throw new DOMException('aborted', 'AbortError');
  };
  try {
    const controller = new AbortController(); controller.abort();
    await assert.rejects(searchApi.analysis(609, controller.signal), { name: 'AbortError' });
  } finally { globalThis.fetch = previous; }
});
