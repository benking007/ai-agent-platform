import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import {
  headingIdByTitle,
  headingIdsInOrder,
  stripInBodyTocSection,
} from './markdownHeadings.js';

const SAMPLE = [
  '# 研究稀宇科技 MiniMax',
  '',
  '## 目录',
  '',
  '- 模块 A：数据基准',
  '- 模块 B：核心结论',
  '',
  '## 模块 A：数据基准',
  '',
  '正文 A',
  '',
  '## 模块 B：核心结论',
  '',
  '正文 B',
].join('\n');

test('stripInBodyTocSection removes the markdown 目录 bullet block only', () => {
  const stripped = stripInBodyTocSection(SAMPLE);
  assert.equal(stripped.includes('## 目录'), false);
  assert.equal(stripped.includes('- 模块 A'), false);
  assert.match(stripped, /## 模块 A：数据基准/);
});

test('stripInBodyTocSection also removes an English Contents block', () => {
  const stripped = stripInBodyTocSection(SAMPLE.replace('## 目录', '## Contents'));
  assert.equal(stripped.includes('## Contents'), false);
  assert.equal(stripped.includes('- 模块 A'), false);
  assert.match(stripped, /## 模块 A：数据基准/);
});

test('heading ids are stable and map toc labels to anchor targets', () => {
  const body = stripInBodyTocSection(SAMPLE);
  const ids = headingIdsInOrder(body);
  assert.equal(ids.length, 3);
  const moduleA = headingIdByTitle(body, '模块 A：数据基准');
  const moduleB = headingIdByTitle(body, '模块 B：核心结论');
  assert.equal(moduleA, ids[1]);
  assert.equal(moduleB, ids[2]);
  assert.ok(moduleA && moduleB);
});

test('reader toc links are styled as clickable controls', () => {
  const css = readFileSync(new URL('../styles.css', import.meta.url), 'utf8');
  assert.match(css, /\.reader-toc-link/);
});

test('Reader wires heading anchors and toc navigation', () => {
  const chat = readFileSync(new URL('../pages/Chat.jsx', import.meta.url), 'utf8');
  assert.match(chat, /withHeadingIds/);
  assert.match(chat, /reader-toc-link/);
  assert.match(chat, /scrollReaderToHeadingId/);
  assert.match(chat, /stripInBodyTocSection/);
});
