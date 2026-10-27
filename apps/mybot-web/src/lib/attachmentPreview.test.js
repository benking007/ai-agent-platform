import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

import {
  attachmentPreviewKind,
  attachmentTextRender,
  openBlobPreviewUrl,
  PREVIEW_TEXT_CHARS,
  readAttachmentText,
} from './attachmentPreview.js';

const chat = readFileSync(new URL('../pages/Chat.jsx', import.meta.url), 'utf8');
const preview = readFileSync(new URL('../components/AttachmentPreview.jsx', import.meta.url), 'utf8');
const css = readFileSync(new URL('../styles.css', import.meta.url), 'utf8');

test('pending composer files classify the same way the library does', () => {
  assert.equal(attachmentPreviewKind({ name: 'bot.png', type: 'image/png' }), 'image');
  assert.equal(attachmentPreviewKind({ name: 'bot.png', type: '' }), 'image');
  assert.equal(attachmentPreviewKind({ name: 'photo.JPEG', type: '' }), 'image');
  assert.equal(attachmentPreviewKind({ name: 'shot.webp', type: '' }), 'image');
  assert.equal(attachmentPreviewKind({ name: 'anim.gif', type: '' }), 'image');
  assert.equal(attachmentPreviewKind({ name: 'photo', type: 'image/jpeg' }), 'image');
  assert.equal(attachmentPreviewKind({ name: '笔记.md', type: 'application/octet-stream' }), 'text');
  assert.equal(attachmentPreviewKind({ name: 'note.txt', type: 'text/plain' }), 'text');
  assert.equal(attachmentPreviewKind({ name: 'rows.csv', type: '' }), 'text');
  assert.equal(attachmentPreviewKind({ name: 'rows.tsv', type: '' }), 'text');
  assert.equal(attachmentPreviewKind({ name: 'meta.json', type: 'application/json' }), 'text');
  assert.equal(attachmentPreviewKind({ name: 'scan.pdf', type: '' }), 'pdf');
  assert.equal(attachmentPreviewKind({ name: 'scan.pdf', type: 'application/pdf' }), 'pdf');
  assert.equal(attachmentPreviewKind({ name: '表.docx', type: '' }), 'binary');
  assert.equal(attachmentPreviewKind({ name: '表.xlsx', type: '' }), 'binary');
  assert.equal(attachmentPreviewKind({ name: '旧.doc', type: '' }), 'binary');
  assert.equal(attachmentPreviewKind({ name: '旧.xls', type: '' }), 'binary');
  assert.equal(attachmentTextRender('笔记.md'), 'markdown');
  assert.equal(attachmentTextRender('rows.csv'), 'plain');
});

test('text preview stops at the library character cap', async () => {
  const long = new File(['字'.repeat(PREVIEW_TEXT_CHARS + 5)], 'note.txt', { type: 'text/plain' });
  const clipped = await readAttachmentText(long);
  assert.equal(clipped.text.length, PREVIEW_TEXT_CHARS);
  assert.equal(clipped.truncated, true);
  const small = await readAttachmentText(new File(['# 标题\n\n正文'], '笔记.md', { type: 'text/markdown' }));
  assert.equal(small.text, '# 标题\n\n正文');
  assert.equal(small.truncated, false);
});

test('preview urls are blob urls without credentials', () => {
  const file = new File(['png'], 'bot.png', { type: 'image/png' });
  assert.equal(
    openBlobPreviewUrl(file, () => 'blob:http://localhost/preview-id'),
    'blob:http://localhost/preview-id',
  );
  assert.throws(
    () => openBlobPreviewUrl(file, () => '/api/mybots/1/library/2/file'),
    /blob URL/,
  );
  assert.throws(
    () => openBlobPreviewUrl(file, () => 'blob:http://localhost/x?token=secret'),
    /blob URL/,
  );
  assert.throws(
    () => openBlobPreviewUrl(file, () => 'https://files.example/bot.png?Authorization=Bearer%20abc'),
    /blob URL/,
  );
});

test('composer chip opens a preview and the remove control stays separate', () => {
  assert.match(chat, /import AttachmentPreview from '\.\.\/components\/AttachmentPreview\.jsx'/);
  assert.match(chat, /className="composer-file-name"/);
  assert.match(chat, /aria-label=\{`预览\$\{item\.name\}`\}/);
  assert.match(chat, /onClick=\{\(\) => openAttachmentPreview\(item\)\}/);
  assert.match(chat, /className="composer-file-remove"/);
  assert.match(chat, /aria-label=\{`移除\$\{item\.name\}`\}/);
  assert.match(chat, /onClick=\{\(event\) => \{\s*event\.stopPropagation\(\);\s*removeAttachment\(item\.key\);\s*\}\}/);
  const removeAt = chat.indexOf('function removeAttachment');
  const removeFn = chat.slice(removeAt, chat.indexOf('function send(', removeAt));
  assert.match(removeFn, /setAttachments\(\(prev\) => prev\.filter\(\(row\) => row\.key !== key\)\)/);
  assert.equal(removeFn.includes('openAttachmentPreview'), false);
  assert.match(preview, /openBlobPreviewUrl\(file\)/);
  assert.match(preview, /<img src=\{url\}/);
  assert.match(preview, /<iframe className="composer-preview-frame" src=\{url\}/);
  assert.match(preview, /href=\{url\} download=\{label\}/);
  assert.equal(preview.includes('Authorization'), false);
  assert.equal(preview.includes('window.open'), false);
  assert.equal(chat.includes('window.open'), false);
  assert.match(css, /\.composer-file-name\s*\{[^}]*cursor:\s*pointer/s);
  assert.match(css, /\.composer-preview-lightbox\s*\{/);
  assert.match(css, /\.composer-preview-frame\s*\{/);
});
