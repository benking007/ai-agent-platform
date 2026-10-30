import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { registerHooks } from 'node:module';
import { fileURLToPath } from 'node:url';
import test from 'node:test';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { transformSync } from 'rolldown/utils';

// Render the real JSX components in Node without starting a server or contacting APIs.
const hook = registerHooks({
  load(url, context, next) {
    if (url.endsWith('.css')) return { format: 'module', source: '', shortCircuit: true };
    if (/\.(?:svg|png|webp|jpe?g)$/.test(url)) return { format: 'module', source: `export default ${JSON.stringify(url)}`, shortCircuit: true };
    if (url.endsWith('.jsx')) {
      const filename = fileURLToPath(url);
      return { format: 'module', source: transformSync(filename, readFileSync(filename, 'utf8'), { jsx: { runtime: 'automatic' } }).code, shortCircuit: true };
    }
    return next(url, context);
  },
});
const { default: LibraryViewer } = await import('../pages/manage/LibraryViewers.jsx');
const { Reader } = await import('../pages/Chat.jsx');
hook.deregister();

test('library reader renders the full Page tail and its current-Page share button', () => {
  const text = '# Report\n\n' + 'line '.repeat(2500) + '\n\nFULL-PAGE-TAIL';
  const html = renderToStaticMarkup(createElement(LibraryViewer, {
    botId: 2,
    viewer: { mode: 'markdown', item: { id: 9, kind: 'file', source: 'bot', ext: 'md', title: 'Current Page' }, text, loading: false },
    onClose() {},
  }));
  assert.match(html, /FULL-PAGE-TAIL/);
  assert.match(html, /library-page-share-button/);
  assert.match(html, /aria-label="分享"/);
  assert.doesNotMatch(html, /选择.*轮次|message_ids|myfund\.work/);
});

test('unsupported files have no misleading Page-share entry, and loading Pages cannot share yet', () => {
  const unsupported = renderToStaticMarkup(createElement(LibraryViewer, {
    botId: 2,
    viewer: { mode: 'text', item: { id: 9, kind: 'file', source: 'upload', ext: 'csv' }, text: 'a,b', loading: false },
    onClose() {},
  }));
  assert.doesNotMatch(unsupported, /library-page-share-button/);
  const loading = renderToStaticMarkup(createElement(LibraryViewer, {
    botId: 2,
    viewer: { mode: 'markdown', item: { id: 9, kind: 'file', source: 'bot', ext: 'md' }, loading: true },
    onClose() {},
  }));
  assert.match(loading, /library-page-share-button[^>]*disabled=""/);
});

test('Reader never offers the old empty conversation selector for an unpersisted Bot Page', () => {
  const html = renderToStaticMarkup(createElement(Reader, {
    botId: 2, reader: { title: 'Unpersisted', markdown: '# Current Page' }, shareMessages: [], onClose() {},
  }));
  assert.doesNotMatch(html, /aria-label="分享"/);
  assert.match(html, /Current Page/);
});

test('persisted Page readers wait for the full file rather than sharing an embedded preview', () => {
  const html = renderToStaticMarkup(createElement(Reader, {
    botId: 2, reader: { title: 'Persisted Page', libraryItemId: 9, markdown: '8k preview must not be used' }, shareMessages: [], onClose() {},
  }));
  assert.match(html, /aria-label="分享" disabled=""/);
  assert.match(html, /aria-busy="true"/);
  assert.doesNotMatch(html, /8k preview must not be used/);
});
