import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { formatReaderShareText } from './readerShare.js';

test('formatReaderShareText joins title and markdown', () => {
  assert.equal(
    formatReaderShareText({ title: '黄金', markdown: '## 结论\n正文' }),
    '# 黄金\n\n## 结论\n正文',
  );
  assert.equal(formatReaderShareText({ markdown: '仅正文' }), '仅正文');
});

test('reader share dialog is wired from the reader sheet', () => {
  const chat = readFileSync(new URL('../pages/Chat.jsx', import.meta.url), 'utf8');
  const dialog = readFileSync(new URL('../components/ReaderShareDialog.jsx', import.meta.url), 'utf8');
  assert.match(chat, /<ReaderShareDialog/);
  assert.match(chat, /aria-label="分享"/);
  assert.match(dialog, /data-testid="reader-share-dialog"/);
  assert.match(dialog, /formatReaderShareText/);
});
