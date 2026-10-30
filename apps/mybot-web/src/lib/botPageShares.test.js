import assert from 'node:assert/strict';
import test from 'node:test';
import { botPageSharesApi, botPageShareUrl, canShareBotLibraryItem, readBotPageDocument, readerShareKind } from './botPageShares.js';
import { botPageShareEn, botPageShareZh, botPageShareText } from './botPageShareStrings.js';

async function withFetch(handler, run) {
  const originalFetch = globalThis.fetch;
  const originalStorage = globalThis.localStorage;
  const calls = [];
  globalThis.localStorage = { getItem: () => 'private-account-token' };
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, options });
    return handler(url, options);
  };
  try { await run(calls); }
  finally {
    globalThis.fetch = originalFetch;
    if (originalStorage === undefined) delete globalThis.localStorage;
    else globalThis.localStorage = originalStorage;
  }
}

test('Bot Page share owner APIs use bot ownership and never send conversation selectors', async () => {
  await withFetch((url, options) => options.method === 'DELETE'
    ? new Response(null, { status: 204 })
    : Response.json({ id: 7, status: 'active', share_path: '/share/token-7' }), async (calls) => {
    const controller = new AbortController();
    await botPageSharesApi.create(2, 9);
    await botPageSharesApi.list(2, { signal: controller.signal });
    await botPageSharesApi.revoke(2, 7);
    assert.equal(await botPageSharesApi.delete(2, 7), null);
    assert.deepEqual(calls.map((row) => [row.url, row.options.method]), [
      ['/api/mybots/2/page-shares', 'POST'],
      ['/api/mybots/2/page-shares', 'GET'],
      ['/api/mybots/2/page-shares/7/revoke', 'POST'],
      ['/api/mybots/2/page-shares/7', 'DELETE'],
    ]);
    assert.deepEqual(JSON.parse(calls[0].options.body), { library_item_id: 9 });
    assert.equal(calls[1].options.signal, controller.signal);
    assert.ok(calls.every((row) => row.options.headers.Authorization === 'Bearer private-account-token'));
    assert.ok(calls.every((row) => !String(row.options.body).includes('message_ids')));
    await assert.rejects(botPageSharesApi.create('bad/bot', 9), TypeError);
    await assert.rejects(botPageSharesApi.create(2, -1), TypeError);
    assert.equal(calls.length, 4);
  });
});

test('generated Page URLs stay on the current site and reject arbitrary response URLs', () => {
  assert.equal(botPageShareUrl({ share_path: '/share/token_abc-123' }, 'https://invstbot.com'), 'https://invstbot.com/share/token_abc-123');
  assert.equal(botPageShareUrl('/share/token_abc-123', 'http://localhost:5174/path'), 'http://localhost:5174/share/token_abc-123');
  for (const path of ['https://myfund.work/share/abc', '//evil.example/share/x', '/share/a?token=other', '/share/a#fragment', '/share/../private', '/share/%2Fapi', '/share/x/extra', '/api/private', '/share/a\\b', '/share/']) {
    assert.equal(botPageShareUrl(path, 'https://invstbot.com'), '', path);
  }
  assert.equal(botPageShareUrl('/share/a', 'javascript:alert(1)'), '');
  assert.equal(botPageShareUrl('/share/a', 'https://user:password@evil.example'), '');
  assert.equal(botPageShareUrl({ url: 'https://myfund.work/share/x' }, 'https://invstbot.com'), '');
});

test('public Page reads never attach account auth, cookies or referrer, and support cancellation', async () => {
  await withFetch(() => Response.json({ title: 'Page', markdown: '# Public text', created_at: '2026-10-30' }), async (calls) => {
    const controller = new AbortController();
    assert.equal((await botPageSharesApi.publicRead('token-7', { signal: controller.signal })).title, 'Page');
    assert.equal(calls[0].url, '/api/mybot-shares/token-7');
    assert.deepEqual(calls[0].options.headers, { Accept: 'application/json' });
    assert.equal(calls[0].options.credentials, 'omit');
    assert.equal(calls[0].options.referrerPolicy, 'no-referrer');
    assert.equal(calls[0].options.cache, 'no-store');
    assert.equal(calls[0].options.signal, controller.signal);
    await assert.rejects(botPageSharesApi.publicRead('../private'), (error) => error.status === 404);
    assert.equal(calls.length, 1);
  });
});

test('public Page failures retain HTTP status without returning private backend details', async () => {
  for (const status of [404, 410, 503]) {
    await withFetch(() => new Response('private backend trace', { status }), async () => {
      await assert.rejects(botPageSharesApi.publicRead('safe_token'), (error) => error.status === status && !error.message.includes('private'));
    });
  }
  await withFetch(() => { throw new TypeError('Failed to fetch'); }, async () => {
    await assert.rejects(botPageSharesApi.publicRead('safe_token'), /Failed to fetch/);
  });
});

test('library Page content is read from the full file and is not cut to an 8k preview', async () => {
  const markdown = '# Long Page\n\n' + '完整内容 '.repeat(5000) + '\n\nEND-OF-FULL-PAGE';
  await withFetch(() => new Response(markdown), async (calls) => {
    const result = await readBotPageDocument(2, 9);
    assert.equal(result, markdown);
    assert.ok(result.length > 8000);
    assert.ok(result.endsWith('END-OF-FULL-PAGE'));
    assert.equal(calls[0].url, '/api/mybots/2/library/9/file');
  });
});

test('only persisted Markdown/text Pages offer Bot sharing, with genuine expert fallback', () => {
  const item = { id: 9, kind: 'file', source: 'bot', ext: 'md' };
  assert.equal(canShareBotLibraryItem(2, item), true);
  assert.equal(canShareBotLibraryItem(2, { ...item, source: 'upload', ext: 'txt' }), true);
  for (const patch of [{ source: 'artifact' }, { kind: 'link' }, { ext: 'pdf' }, { ext: 'csv' }, { ext: 'json' }, { id: -1 }]) {
    assert.equal(canShareBotLibraryItem(2, { ...item, ...patch }), false);
  }
  const expert = { shareSessionId: 'f458b063-1cd6-4ef8-a670-3df0bdd0c634', shareMessages: [{ role: 'user', content: 'original question' }] };
  assert.equal(readerShareKind({ botId: 2, libraryItemId: 9, ...expert }), 'page');
  assert.equal(readerShareKind({ libraryItemId: 9, ...expert }), null);
  assert.equal(readerShareKind(expert), 'expert');
  assert.equal(readerShareKind({ shareSessionId: 'mybot:2:9', shareMessages: expert.shareMessages }), null);
  assert.equal(readerShareKind({ shareSessionId: expert.shareSessionId, shareMessages: [] }), null);
  assert.equal(readerShareKind({}), null);
});

test('creation consent and copy fallback have complete bilingual Page-specific copy', () => {
  assert.deepEqual(Object.keys(botPageShareZh).sort(), Object.keys(botPageShareEn).sort());
  assert.match(botPageShareText('zh', 'exposure'), /公开快照.*任何.*无需登录/);
  assert.match(botPageShareText('en', 'scope'), /not images, attachments, other conversations/);
  assert.match(botPageShareText('zh', 'manualCopy'), /链接已创建.*Ctrl\+C/);
});
