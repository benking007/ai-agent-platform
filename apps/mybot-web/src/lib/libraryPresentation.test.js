import assert from 'node:assert/strict';
import test from 'node:test';

import {
  hostLabel,
  isBareUrl,
  libraryExt,
  libraryHoverUnavailable,
  libraryOpenMode,
  libraryRowTitle,
  libraryRowType,
  libraryTypeLabel,
  safeHttpUrl,
} from './libraryPresentation.js';

test('library rows keep a type and never use a raw url as the title', () => {
  const link = {
    kind: 'link',
    title: 'https://example.com/report',
    url: 'https://example.com/report',
  };
  assert.equal(libraryRowType(link), 'link');
  assert.equal(libraryTypeLabel('link'), '页面');
  assert.equal(libraryRowTitle(link), 'example.com');
  assert.equal(isBareUrl(libraryRowTitle(link)), false);

  const titled = { kind: 'link', title: '三季报', url: 'https://news.example/q3' };
  assert.equal(libraryRowTitle(titled), '三季报');
  assert.equal(hostLabel('https://www.example.com/a'), 'example.com');

  assert.equal(libraryRowType({ kind: 'image', title: 'shot.png', ext: 'png' }), 'image');
  assert.equal(libraryRowType({ kind: 'file', title: 'note.md', ext: 'md' }), 'markdown');
  assert.equal(libraryRowType({ kind: 'file', title: 'brief.pdf', ext: 'pdf' }), 'pdf');
  assert.equal(libraryRowType({ kind: 'file', title: 'memo.docx' }), 'docx');
  assert.equal(libraryExt({ kind: 'file', title: 'memo.docx' }), 'docx');
  assert.equal(libraryRowType({ kind: 'file', title: 'sheet.xlsx', ext: 'xlsx' }), 'xlsx');
  assert.equal(libraryRowType({ kind: 'file', title: 'old.xls', ext: 'xls' }), 'xls');
  assert.equal(libraryTypeLabel('docx'), 'Word');
  assert.equal(libraryTypeLabel('xlsx'), 'Excel');
  assert.equal(libraryRowType({ kind: 'file', title: 'plain.txt', ext: 'txt' }), 'text');
  assert.equal(libraryRowTitle({ kind: 'file', title: 'note.md' }), 'note.md');
});

test('library open and hover follow the type', () => {
  assert.equal(libraryOpenMode('image'), 'image');
  assert.equal(libraryOpenMode('markdown'), 'markdown');
  assert.equal(libraryOpenMode('link'), 'web');
  assert.equal(libraryOpenMode('pdf'), 'pdf');
  assert.equal(libraryOpenMode('docx'), 'office');
  assert.equal(libraryOpenMode('xlsx'), 'office');
  assert.equal(libraryHoverUnavailable('image'), false);
  assert.equal(libraryHoverUnavailable('link'), false);
  assert.equal(libraryHoverUnavailable('markdown'), true);
  assert.equal(libraryHoverUnavailable('pdf'), true);
  assert.equal(safeHttpUrl('https://example.com/a'), 'https://example.com/a');
  assert.equal(safeHttpUrl('javascript:alert(1)'), '');
  assert.equal(safeHttpUrl('not a url'), '');
});
