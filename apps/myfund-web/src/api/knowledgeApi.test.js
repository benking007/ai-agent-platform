import { afterEach, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { knowledgeApi } from './client.js';

describe('knowledgeApi', () => {
  const originalFetch = globalThis.fetch;
  const originalLocalStorage = globalThis.localStorage;

  afterEach(() => {
    globalThis.fetch = originalFetch;
    if (originalLocalStorage === undefined) delete globalThis.localStorage;
    else globalThis.localStorage = originalLocalStorage;
  });

  function captureRequests() {
    const requests = [];
    globalThis.localStorage = {
      getItem: (key) => (key === 'myfund_token' ? 'knowledge-token' : null),
    };
    globalThis.fetch = async (url, options) => {
      requests.push({ url, options });
      return {
        ok: true,
        status: 200,
        text: async () => '{}',
      };
    };
    return requests;
  }

  it('builds encoded graph and document queries through the authenticated client', async () => {
    const requests = captureRequests();
    await knowledgeApi.graph({
      limit: 50,
      entityType: 'industry',
      watchlisted: true,
      includeDocs: true,
    });
    await knowledgeApi.docs({ page: 2, pageSize: 25, status: 'done' });

    assert.equal(
      requests[0].url,
      '/api/knowledge/graph?limit=50&entity_type=industry&watchlisted=1&include_docs=1',
    );
    assert.equal(requests[0].options.headers.Authorization, 'Bearer knowledge-token');
    assert.equal(
      requests[1].url,
      '/api/knowledge/docs?page=2&page_size=25&status=done',
    );
  });

  it('maps detail, stats, and reindex methods to their API endpoints', async () => {
    const requests = captureRequests();
    await knowledgeApi.stats();
    await knowledgeApi.entity('entity/id');
    await knowledgeApi.doc('doc/id');
    await knowledgeApi.reindex();

    assert.deepEqual(requests.map(({ url }) => url), [
      '/api/knowledge/stats',
      '/api/knowledge/entities/entity%2Fid',
      '/api/knowledge/docs/doc%2Fid',
      '/api/knowledge/reindex',
    ]);
    assert.equal(requests[3].options.method, 'POST');
    assert.equal(requests[3].options.body, '{}');
  });
});
