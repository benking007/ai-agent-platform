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
test('all heading levels and nested emphasis retain plain product names and ticker code', () => {
  const protectedNodes = [
    ...Array.from({ length: 6 }, (_, index) => ({ type: 'heading', depth: index + 1, children: [{ type: 'text', value: '贵州茅台' }, { type: 'strong', children: [{ type: 'inlineCode', value: '600519' }] }] })),
    { type: 'strong', children: [{ type: 'text', value: '贵州茅台' }, { type: 'emphasis', children: [{ type: 'inlineCode', value: '600519' }] }] },
    { type: 'emphasis', children: [{ type: 'text', value: '茅台' }, { type: 'strong', children: [{ type: 'text', value: '600519' }] }] },
  ];
  const originals = structuredClone(protectedNodes);
  const body = { type: 'paragraph', children: [
    { type: 'text', value: '研究贵州茅台，' },
    ...protectedNodes.slice(6),
    { type: 'text', value: '正文代码600519。' },
  ] };
  const tree = { type: 'root', children: [...protectedNodes.slice(0, 6), body] };
  remarkInstrumentMentions(matches)()(tree);
  assert.deepEqual(tree.children.slice(0, 6), originals.slice(0, 6));
  assert.deepEqual(body.children.filter((node) => ['strong', 'emphasis'].includes(node.type)), originals.slice(6));
  assert.deepEqual(body.children.filter((node) => node.type === 'link').map((node) => node.children[0].value), ['贵州茅台', '600519']);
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
