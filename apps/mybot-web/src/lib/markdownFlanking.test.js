import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { unified } from 'unified';
import remarkParse from 'remark-parse';
import remarkGfm from 'remark-gfm';
import { CJK_EMPHASIS_BREAK, repairCjkEmphasisFlanking } from './markdownFlanking.js';

const REPRO = '好的，一次性提醒已建好：**今天 21:54（约 1 分钟后）**提醒你起来站一会儿…';

function strongTexts(markdown) {
  const tree = unified().use(remarkParse).use(remarkGfm).parse(markdown);
  const found = [];
  const walk = (node) => {
    if (!node || typeof node !== 'object') return;
    if (node.type === 'strong') {
      found.push((node.children || []).map((child) => child.value || '').join(''));
    }
    for (const child of node.children || []) walk(child);
  };
  walk(tree);
  return found;
}

test('repro: CJK letter after punct-closed ** becomes strong, not literal stars', () => {
  assert.deepEqual(strongTexts(REPRO), []);
  const repaired = repairCjkEmphasisFlanking(REPRO);
  assert.equal(
    repaired.includes(`）**${CJK_EMPHASIS_BREAK}提醒`),
    true,
    'inserts a Zs break after the closer so it is right-flanking',
  );
  assert.deepEqual(strongTexts(repaired), ['今天 21:54（约 1 分钟后）']);
  assert.equal(repaired.includes('**今天'), true);
});

test('same flanking hole on __ is repaired; already-valid and ASCII near-misses stay put', () => {
  const underscore = '好的，一次性提醒已建好：__今天 21:54（约 1 分钟后）__提醒你起来站一会儿…';
  assert.deepEqual(strongTexts(underscore), []);
  assert.deepEqual(
    strongTexts(repairCjkEmphasisFlanking(underscore)),
    ['今天 21:54（约 1 分钟后）'],
  );

  const alreadySpaced = '好的，一次性提醒已建好：**今天 21:54（约 1 分钟后）** 提醒你起来站一会儿…';
  assert.equal(repairCjkEmphasisFlanking(alreadySpaced), alreadySpaced);
  assert.deepEqual(strongTexts(alreadySpaced), ['今天 21:54（约 1 分钟后）']);

  const asciiNearMiss = 'see **(after)**yes';
  assert.equal(repairCjkEmphasisFlanking(asciiNearMiss), asciiNearMiss);
  assert.deepEqual(strongTexts(asciiNearMiss), []);
});

test('fenced and inline code keep literal **; chat renderer wires the preprocess', () => {
  const fenced = ['```', REPRO, '```'].join('\n');
  assert.equal(repairCjkEmphasisFlanking(fenced), fenced);
  const inline = 'code `）**提醒` ok';
  assert.equal(repairCjkEmphasisFlanking(inline), inline);

  const markdown = readFileSync(new URL('./markdown.jsx', import.meta.url), 'utf8');
  assert.match(markdown, /repairCjkEmphasisFlanking/);
  assert.match(markdown, /\{source\}/);
});
