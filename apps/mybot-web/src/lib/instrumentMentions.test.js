import test from 'node:test';
import assert from 'node:assert/strict';
import { cleanProductMatches, splitProductMentions, remarkInstrumentMentions } from './instrumentMentions.js';
import { remarkHeadingIds } from './markdownHeadings.js';

const stock = { symbol: '600519', name: '贵州茅台', type: 'stock', market: 'CN', exchange: 'SH' };
const matches = cleanProductMatches([{ text: '600519', targets: [stock] }, { text: '贵州茅台', targets: [stock] }, { text: '茅台', targets: [stock] }]);
test('literal longest product names and codes preserve surrounding Chinese and punctuation', () => {
  const parts = splitProductMentions('研究贵州茅台（600519），而不是16005190。', matches);
  assert.deepEqual(parts.filter((p) => p.type === 'product').map((p) => p.value), ['贵州茅台', '600519']);
  assert.equal(parts.map((p) => p.value).join(''), '研究贵州茅台（600519），而不是16005190。');
  assert.equal(splitProductMentions('https://test.example/贵州茅台/600519 user600519@test.com 600519.00', matches).filter((p) => p.type === 'product').length, 0);
});
test('invalid product targets and repeated labels are not converted to actions', () => {
  assert.equal(cleanProductMatches([{ text: 'a', targets: [{ ...stock, symbol: 'https://evil.test' }] }, { text: 'b', targets: [{ ...stock, type: 'script' }] }]).length, 0);
  assert.equal(cleanProductMatches([...matches, ...matches]).length, 3);
});
test('Markdown keeps fenced code, existing links and references intact; exact inline tickers become product links', () => {
  const tree = { type: 'root', children: [
    { type: 'paragraph', children: [{ type: 'text', value: '贵州茅台 ' }, { type: 'inlineCode', value: '600519' }] },
    { type: 'link', url: 'https://test.example', children: [{ type: 'strong', children: [{ type: 'text', value: '贵州茅台' }] }] },
    { type: 'code', value: 'SELECT 600519' },
    { type: 'inlineCode', value: 'const x = 600519' },
  ] };
  remarkInstrumentMentions(matches)()(tree);
  assert.equal(tree.children[0].children[0].type, 'link');
  assert.equal(tree.children[0].children[2].type, 'link');
  assert.equal(tree.children[1].children[0].children[0].type, 'text');
  assert.equal(tree.children[2].type, 'code');
  assert.equal(tree.children[3].type, 'inlineCode');
});
test('async product annotation and repeat Markdown parsing retain document heading anchors', () => {
  const ids = ['贵州茅台', '结论', '风险'];
  const tree = { type: 'root', children: ids.map((id) => ({ type: 'heading', children: [{ type: 'text', value: id }] })) };
  const annotate = remarkHeadingIds(ids)();
  annotate(tree);
  remarkInstrumentMentions(matches)()(tree);
  annotate(tree);
  assert.deepEqual(tree.children.map((node) => node.data.hProperties.id), ids);
});
