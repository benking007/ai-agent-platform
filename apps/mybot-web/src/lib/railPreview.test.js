import assert from 'node:assert/strict';
import test from 'node:test';
import { railReplyTitle } from './railPreview.js';

test('rail uses the latest reply title and omits Page metadata and Markdown decoration', () => {
  assert.equal(railReplyTitle('<!--library_page {"id":87} -->\n\n## **现金流质量**\n\n后续正文'), '现金流质量');
  assert.equal(railReplyTitle('结论：保持观察。\n<!--library_page {"id":87} -->'), '结论：保持观察。');
  assert.equal(railReplyTitle('[报告标题](https://example.invalid) 与 `估值`'), '报告标题 与 估值');
  assert.equal(railReplyTitle('```json\n{"internal":1}\n```\n实际回复'), '实际回复');
});
test('empty or long responses stay safe for navigation and never use a persona fallback', () => {
  assert.equal(railReplyTitle(null), ''); assert.equal(railReplyTitle('<!-- incomplete metadata'), '');
  assert.equal(Array.from(railReplyTitle('长'.repeat(20000))).length, 300);
});
