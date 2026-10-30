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
import { parseMessageAttachments, visibleImageSlots } from './messageAttachments.js';

const chat = readFileSync(new URL('../pages/Chat.jsx', import.meta.url), 'utf8');
const gallery = readFileSync(new URL('../components/ImageGallery.jsx', import.meta.url), 'utf8');
const row = readFileSync(new URL('../components/AttachmentRow.jsx', import.meta.url), 'utf8');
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

test('five images show two thumbs and a +3 overlay', () => {
  const images = [1, 2, 3, 4, 5].map((n) => ({ id: String(n), name: `${n}.png` }));
  const slots = visibleImageSlots(images);
  assert.equal(slots.length, 2);
  assert.equal(slots[0].overlay, 0);
  assert.equal(slots[1].overlay, 3);
  assert.equal(slots[1].item.name, '2.png');
  const pair = visibleImageSlots(images.slice(0, 2));
  assert.equal(pair.length, 2);
  assert.equal(pair[1].overlay, 0);
  const id = 'a'.repeat(32);
  const fileId = 'b'.repeat(32);
  const parsed = parseMessageAttachments(
    `看看这张图\n\n[图片附件：/uploads/${id}.png]\n[文件附件：/uploads/${fileId}.md 名称:笔记.md]`,
  );
  assert.equal(parsed.text, '看看这张图');
  assert.equal(parsed.images[0].id, id);
  assert.equal(parsed.files[0].name, '笔记.md');
  assert.equal(parsed.text.includes('附件：'), false);
});

test('image row opens a fullscreen gallery and files stay names', () => {
  assert.match(chat, /import ImageGallery from '\.\.\/components\/ImageGallery\.jsx'/);
  assert.match(chat, /import AttachmentRow from '\.\.\/components\/AttachmentRow\.jsx'/);
  assert.match(chat, /MAX_MESSAGE_ATTACHMENTS/);
  assert.match(chat, /picked\.slice\(0, room\)/);
  assert.match(chat, /mybotsApi\.fileBlob/);
  assert.match(chat, /sendMessageAttempt\(/);
  assert.match(chat, /mybotsApi\.send\(id, text, uploaded, options\)/);
  assert.equal(chat.includes('AttachmentPreview'), false);
  assert.equal(chat.includes('window.open'), false);
  assert.match(row, /<span className="attach-file-name">/);
  assert.match(row, /attach-thumb-more/);
  assert.equal(row.includes('<img'), true);
  const removeAt = chat.indexOf('function removeAttachment');
  const removeFn = chat.slice(removeAt, chat.indexOf('function send(', removeAt));
  assert.match(removeFn, /setAttachments\(\(prev\) => prev\.filter\(\(row\) => row\.key !== key\)\)/);
  assert.equal(removeFn.includes('openGallery'), false);
  assert.match(gallery, /aria-label=\{t\('chat\.download'\)\}/);
  assert.match(gallery, /aria-label=\{t\('common\.close'\)\}/);
  assert.match(gallery, /download=\{current\.name/);
  assert.match(gallery, /className="image-gallery-tools"/);
  assert.equal(gallery.includes('Authorization'), false);
  assert.equal(gallery.includes('window.open'), false);
  assert.match(css, /\.attach-row\s*\{[^}]*display:\s*flex/s);
  assert.match(css, /\.attach-thumb-more\s*\{[^}]*background:\s*rgba\(17,\s*20,\s*24,\s*0\.62\)/s);
  assert.match(css, /\.image-gallery\s*\{[^}]*background:\s*rgba\(0,\s*0,\s*0,\s*0\.78\)/s);
  assert.match(css, /\.image-gallery-tools\s*\{[^}]*right:\s*16px/s);
  assert.match(css, /\.image-gallery-download\s*\{/);
  assert.match(css, /\.image-gallery-close\s*\{/);
});
