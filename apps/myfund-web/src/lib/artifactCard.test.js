import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { readFileSync } from 'node:fs';
import {
  artifactMessageKey,
  extractArtifactMeta,
  firstArtifactMessageKey,
  messageHasArtifact,
} from './artifactCard.js';
import { dictionaries } from './i18n.js';

function artifactMessage(id, { md = 'a.md', html = 'a.html', title = '报告' } = {}) {
  return { id, role: 'assistant', artifact: { title, md_rel: md, html_rel: html } };
}

describe('extractArtifactMeta', () => {
  it('reads message.artifact when md+html are present', () => {
    const artifact = { title: 'T', md_rel: 'x.md', html_rel: 'x.html' };
    assert.equal(extractArtifactMeta({ artifact }), artifact);
  });

  it('falls back to the last artifact event', () => {
    const msg = {
      events: [
        { kind: 'tool', md_rel: 'a.md' },
        { kind: 'artifact', title: 'R', md_rel: 'r.md', html_rel: 'r.html' },
      ],
    };
    assert.deepEqual(extractArtifactMeta(msg), { title: 'R', md_rel: 'r.md', html_rel: 'r.html' });
  });

  it('returns null when there is no artifact', () => {
    assert.equal(extractArtifactMeta({ events: [{ kind: 'tool' }] }), null);
    assert.equal(messageHasArtifact({}), false);
  });
});

describe('firstArtifactMessageKey', () => {
  it('returns null when no message carries an artifact', () => {
    assert.equal(firstArtifactMessageKey([{ role: 'user' }, { role: 'assistant' }]), null);
    assert.equal(firstArtifactMessageKey([]), null);
  });

  it('prefers the message id of the first artifact-bearing message', () => {
    const messages = [
      { id: 'u1', role: 'user', content: 'first' },
      artifactMessage('a1'),
      artifactMessage('a2'),
    ];
    assert.equal(firstArtifactMessageKey(messages), 'a1');
  });

  it('skips earlier user/non-artifact messages, landing on the first assistant with an artifact', () => {
    const messages = [
      { id: 'u0', role: 'user', content: 'hi' },
      { id: 'a0', role: 'assistant', content: 'no artifact' },
      { id: 'u1', role: 'user', content: 'again' },
      artifactMessage('a1'),
    ];
    assert.equal(firstArtifactMessageKey(messages), 'a1');
  });

  it('falls back to a position key when the message has no id', () => {
    const messages = [
      { role: 'user', content: 'hi' },
      { role: 'assistant', content: 'no' },
      { role: 'assistant', artifact: { title: 'R', md_rel: 'r.md', html_rel: 'r.html' } },
    ];
    assert.equal(firstArtifactMessageKey(messages), 'index:2');
    assert.equal(artifactMessageKey(messages[2], 2), 'index:2');
  });

  it('detects artifacts from events, not only message.artifact', () => {
    const messages = [
      { id: 'u1', role: 'user', content: 'x' },
      {
        id: 'a1',
        role: 'assistant',
        events: [{ kind: 'artifact', title: 'R', md_rel: 'r.md', html_rel: 'r.html' }],
      },
    ];
    assert.equal(firstArtifactMessageKey(messages), 'a1');
  });
});

describe('collapsed card lazy rendering', () => {
  it('gates md/html fetches behind open and keeps every card collapsed by default', () => {
    const src = readFileSync(new URL('../components/ChatStream.jsx', import.meta.url), 'utf8');

    // open 状态由 defaultExpanded 初始化，默认收起
    assert.match(src, /function AnalysisArtifactCard\(\{ artifact, defaultExpanded = false \}\)/);
    assert.match(src, /const \[open, setOpen\] = useState\(defaultExpanded\);/);

    // 收起时不渲染预览区、页签与操作栏（条件片段）
    assert.match(src, /\{open && \(\s*<>\s*<div className="analysis-artifact-tabs"/);

    // 展开按钮带 aria-expanded，文案走 i18n
    assert.match(src, /className="analysis-artifact-toggle"\s+aria-expanded=\{open\}/);
    assert.match(src, /t\('chat\.expandArtifact'\)/);
    assert.match(src, /t\('chat\.collapseArtifact'\)/);

    // 收起态不做网络请求：md/html 请求都被 open 门控，且路径未变不重复拉取
    assert.match(src, /if \(!open \|\| !mdPath \|\| mdPath === loadedMdPathRef\.current\) return undefined;/);
    assert.match(src, /if \(!open \|\| !htmlPath \|\| htmlPath === loadedHtmlPathRef\.current\) return undefined;/);

    // 渲染处一律不传 defaultExpanded，走组件默认 false
    assert.doesNotMatch(src, /defaultExpanded=\{artifactMessageKey/);
    assert.match(src, /<AnalysisArtifactCard artifact=\{artifact\} \/>/);
    assert.doesNotMatch(src, /firstArtifactKey/);
  });

  it('exposes the zh/en labels for the toggle', () => {
    assert.equal(dictionaries.zh['chat.expandArtifact'], '展开预览');
    assert.equal(dictionaries.zh['chat.collapseArtifact'], '收起预览');
    assert.equal(dictionaries.en['chat.expandArtifact'], 'Expand preview');
    assert.equal(dictionaries.en['chat.collapseArtifact'], 'Collapse preview');
  });
});

const artifactCss = readFileSync(new URL('../styles/analysis-artifact.css', import.meta.url), 'utf8');

function extractAtMediaBlock(cssText, query) {
  const marker = `@media ${query}`;
  const idx = cssText.indexOf(marker);
  if (idx < 0) return '';
  const open = cssText.indexOf('{', idx);
  let depth = 0;
  for (let i = open; i < cssText.length; i += 1) {
    if (cssText[i] === '{') depth += 1;
    else if (cssText[i] === '}') {
      depth -= 1;
      if (depth === 0) return cssText.slice(open + 1, i);
    }
  }
  return '';
}

function declarationBlocks(cssText, wantedSelector) {
  const blocks = [];
  const re = /([^{}]+)\{([^{}]+)\}/g;
  let match;
  while ((match = re.exec(cssText))) {
    const selectors = match[1]
      .replace(/\/\*[\s\S]*?\*\//g, '')
      .split(',')
      .map((s) => s.trim().replace(/\s+/g, ' '))
      .filter(Boolean);
    if (selectors.includes(wantedSelector)) blocks.push(match[2]);
  }
  return blocks;
}

describe('mobile analysis artifact head alignment', () => {
  const mobileQuery = '(max-width: 640px)';
  const mobile = extractAtMediaBlock(artifactCss, mobileQuery);
  const desktop = artifactCss.slice(0, artifactCss.indexOf(`@media ${mobileQuery}`));

  it('aligns collapsed mobile head to flex-start so both states stay left-aligned', () => {
    const collapsedHeads = declarationBlocks(
      mobile,
      '.analysis-artifact-card.is-collapsed .analysis-artifact-head',
    );
    assert.ok(collapsedHeads.length >= 1, 'mobile collapsed head rule should exist');
    assert.match(collapsedHeads.join('\n'), /align-items:\s*flex-start/);
  });

  it('left-aligns the whole mobile action row instead of only the open link', () => {
    const actionBlocks = declarationBlocks(mobile, '.analysis-artifact-head-actions');
    assert.ok(actionBlocks.length >= 1, 'mobile head-actions rule should exist');
    assert.match(actionBlocks.join('\n'), /align-self:\s*flex-start/);
    assert.doesNotMatch(mobile, /\.analysis-artifact-open\s*\{/);
  });

  it('keeps desktop collapsed head vertically centered', () => {
    const desktopCollapsed = declarationBlocks(
      desktop,
      '.analysis-artifact-card.is-collapsed .analysis-artifact-head',
    );
    assert.ok(desktopCollapsed.length >= 1, 'desktop collapsed head rule should remain');
    assert.match(desktopCollapsed.join('\n'), /align-items:\s*center/);
  });
});

describe('analysis artifact card horizontal alignment', () => {
  const mobileQuery = '(max-width: 640px)';
  const mobile = extractAtMediaBlock(artifactCss, mobileQuery);
  const desktop = artifactCss.slice(0, artifactCss.indexOf(`@media ${mobileQuery}`));

  it('keeps the card on the same track as the composer without outward expansion', () => {
    const cards = declarationBlocks(desktop, '.analysis-artifact-card');
    assert.ok(cards.length >= 1, 'card rule should exist');
    assert.match(cards.join('\n'), /width:\s*min\(100%,\s*860px\)/);
    assert.match(cards.join('\n'), /margin-top:\s*14px/);
    assert.doesNotMatch(cards.join('\n'), /margin:\s*14px -8px 0/);
    assert.doesNotMatch(cards.join('\n'), /-8px/);
  });

  it('unifies mobile preview padding with the card head horizontal inset', () => {
    const previewBlocks = declarationBlocks(mobile, '.analysis-artifact-preview');
    assert.ok(previewBlocks.length >= 1, 'mobile preview rule should exist');
    assert.match(previewBlocks.join('\n'), /padding:\s*18px/);
    assert.doesNotMatch(previewBlocks.join('\n'), /padding:\s*13px/);

    const headBlocks = declarationBlocks(desktop, '.analysis-artifact-head');
    const headPad = headBlocks.join('\n').match(/padding:\s*\d+px\s+(\d+)px/);
    assert.ok(headPad, 'head padding should exist');
    assert.equal(headPad[1], '18');
    assert.match(previewBlocks.join('\n'), new RegExp(`padding:\\s*${headPad[1]}px`));
  });
});
