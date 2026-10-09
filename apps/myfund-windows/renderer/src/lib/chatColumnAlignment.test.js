import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, it } from 'node:test';

const components = readFileSync(new URL('../styles/components.css', import.meta.url), 'utf8');
const prose = readFileSync(new URL('../styles/prose.css', import.meta.url), 'utf8');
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

function decls(cssText, wantedSelector, prop) {
  return declarationBlocks(cssText, wantedSelector)
    .map((block) => block.match(new RegExp(`${prop.replace(/[-]/g, '\\-')}:\\s*([^;]+);`))?.[1]?.trim())
    .filter(Boolean);
}

function horizontalPadding(value) {
  const parts = value.split(/\s+/);
  if (parts.length === 1) return parts[0];
  if (parts.length === 2 || parts.length === 3) return parts[1];
  return parts[1];
}

describe('chat column alignment contract', () => {
  const mobileQuery = '(max-width: 767px)';
  const desktop = components.slice(0, components.indexOf(`@media ${mobileQuery}`));
  const mobile = extractAtMediaBlock(components, mobileQuery);

  it('keeps .chat-messages-content horizontal padding aligned with .chat-composer', () => {
    const contentDesktop = decls(desktop, '.chat-messages-content', 'padding');
    const contentMobile = decls(mobile, '.chat-messages-content', 'padding');
    const composerDesktop = decls(desktop, '.chat-composer', 'padding');
    const composerMobile = decls(mobile, '.chat-composer', 'padding');

    assert.ok(contentDesktop.includes('8px 32px 20px'));
    assert.ok(contentMobile.includes('8px 12px 14px'));
    assert.ok(composerDesktop.includes('8px 32px 28px'));
    assert.ok(composerMobile.includes('8px 12px 16px'));
    assert.equal(horizontalPadding(contentDesktop[0]), horizontalPadding(composerDesktop[0]));
    assert.equal(horizontalPadding(contentMobile[0]), horizontalPadding(composerMobile[0]));
  });

  it('narrows chat body copy by 15px on each side', () => {
    const bodyBlocks = [
      ...declarationBlocks(prose, '.msg-body'),
      ...declarationBlocks(prose, '.msg-body.markdown-body'),
    ];
    assert.ok(bodyBlocks.length >= 1, '.msg-body padding rule should exist');
    const joined = bodyBlocks.join('\n');
    assert.match(joined, /padding-left:\s*15px/);
    assert.match(joined, /padding-right:\s*15px/);
  });

  it('gives .chat-stream a positioning context and composer reserve', () => {
    const blocks = declarationBlocks(desktop, '.chat-stream');
    assert.ok(blocks.length >= 1, '.chat-stream rule should exist');
    const joined = blocks.join('\n');
    assert.match(joined, /position:\s*relative/);
    assert.doesNotMatch(joined, /--composer-space:\s*152px/);
    assert.match(joined, /--composer-offset:\s*0px/);
    assert.match(joined, /--composer-space:\s*calc\(\s*var\(--composer-height,\s*152px\)\s*\+\s*var\(--composer-offset,\s*0px\)\s*\)/);
    const mobileBlocks = declarationBlocks(mobile, '.chat-stream');
    assert.ok(mobileBlocks.length >= 1, 'mobile .chat-stream rule should exist');
    assert.doesNotMatch(mobileBlocks.join('\n'), /--composer-space:\s*140px/);
    assert.match(mobileBlocks.join('\n'), /--composer-offset:\s*10px/);
    assert.match(mobileBlocks.join('\n'), /--composer-space:\s*calc\(\s*var\(--composer-height,\s*140px\)\s*\+\s*var\(--composer-offset,\s*10px\)\s*\)/);
  });

  it('gives .chat-composer a translucent frosted-glass bar', () => {
    const blocks = declarationBlocks(desktop, '.chat-composer');
    assert.ok(blocks.length >= 1, '.chat-composer rule should exist');
    const joined = blocks.join('\n');
    assert.match(joined, /position:\s*absolute/);
    assert.match(joined, /left:\s*0/);
    assert.match(joined, /right:\s*0/);
    assert.match(joined, /bottom:\s*var\(--composer-offset,\s*0px\)/);
    assert.match(joined, /z-index:\s*6/);
    assert.match(joined, /background:\s*transparent/);
  });

  it('输入卡 30% 毛玻璃', () => {
    const blocks = declarationBlocks(desktop, '.command-bar-dock');
    assert.ok(blocks.length >= 1, '.command-bar-dock rule should exist');
    const joined = blocks.join('\n');
    assert.match(joined, /color-mix\(in srgb, var\(--card-bg\) 30%, transparent\)/);
    assert.match(joined, /-webkit-backdrop-filter:\s*blur\(10px\) saturate\(160%\)/);
    assert.match(joined, /(?<!-webkit-)backdrop-filter:\s*blur\(10px\) saturate\(160%\)/);
  });

  it('用户消息卡 30% 毛玻璃', () => {
    const blocks = declarationBlocks(desktop, '.msg-user-card');
    assert.ok(blocks.length >= 1, '.msg-user-card rule should exist');
    const joined = blocks.join('\n');
    assert.match(joined, /color-mix\(in srgb, var\(--card-bg\) 30%, transparent\)/);
    assert.match(joined, /-webkit-backdrop-filter:\s*blur\(10px\) saturate\(160%\)/);
    assert.match(joined, /(?<!-webkit-)backdrop-filter:\s*blur\(10px\) saturate\(160%\)/);
  });

  // is-current 只承载当前轮语义（透明底 + 单层 blur），每一轮吸顶改由 .chat-turn .msg-user 负责，避免只挂最后一轮
  it('置顶悬浮容器不再叠加底色', () => {
    const blocks = declarationBlocks(desktop, '.msg-user.is-current');
    assert.ok(blocks.length >= 1, '.msg-user.is-current rule should exist');
    const joined = blocks.join('\n');
    assert.match(joined, /background:\s*transparent/);
    assert.match(joined, /-webkit-backdrop-filter:\s*blur\(10px\) saturate\(160%\)/);
    assert.match(joined, /(?<!-webkit-)backdrop-filter:\s*blur\(10px\) saturate\(160%\)/);
    assert.doesNotMatch(joined, /color-mix\(in srgb, var\(--content-bg\)/);
    assert.doesNotMatch(joined, /background:\s*var\(--content-bg\);/);
  });

  it('用户消息卡与输入卡半透明背景一致', () => {
    const cardBg = decls(desktop, '.msg-user-card', 'background');
    const dockBg = decls(desktop, '.command-bar-dock', 'background');
    assert.ok(cardBg.length >= 1, '.msg-user-card background should exist');
    assert.ok(dockBg.length >= 1, '.command-bar-dock background should exist');
    assert.equal(cardBg.at(-1), dockBg.at(-1));
    assert.equal(cardBg.at(-1), 'color-mix(in srgb, var(--card-bg) 30%, transparent)');
  });

  // 容器已无底色，悬浮卡与输入卡均为单层 30% color-mix，等效不透明度 = 30%
  it('悬浮卡与输入卡等效不透明度均为 30%', () => {
    const cardBg = decls(desktop, '.msg-user-card', 'background');
    const dockBg = decls(desktop, '.command-bar-dock', 'background');
    assert.equal(cardBg.at(-1), dockBg.at(-1));
    assert.equal(cardBg.at(-1), 'color-mix(in srgb, var(--card-bg) 30%, transparent)');
    assert.equal(dockBg.at(-1), 'color-mix(in srgb, var(--card-bg) 30%, transparent)');
  });

  it('does not reintroduce a composer frost slab via ::before or ::after', () => {
    assert.doesNotMatch(components, /\.chat-composer::before/);
    assert.doesNotMatch(components, /\.chat-composer::after/);
  });

  it('lets messages scroll under the floating composer', () => {
    const blocks = declarationBlocks(desktop, '.chat-messages');
    assert.ok(blocks.length >= 1, '.chat-messages rule should exist');
    assert.match(blocks[0], /padding-bottom:\s*var\(--composer-space\)/);
  });

  it('reserves both scrollbar gutters on .chat-messages', () => {
    const blocks = declarationBlocks(desktop, '.chat-messages');
    assert.ok(blocks.length >= 1, '.chat-messages rule should exist');
    assert.match(blocks[0], /scrollbar-gutter:\s*stable both-edges/);
  });

  it('keeps artifact cards on the composer track without negative margins', () => {
    const cards = declarationBlocks(artifactCss, '.analysis-artifact-card');
    assert.ok(cards.length >= 1, '.analysis-artifact-card rule should exist');
    assert.match(cards.join('\n'), /width:\s*min\(100%,\s*860px\)/);
    assert.doesNotMatch(cards.join('\n'), /margin-left:\s*-8px/);
    assert.doesNotMatch(cards.join('\n'), /margin-right:\s*-8px/);
    assert.doesNotMatch(cards.join('\n'), /margin:\s*[^;]*-8px/);
  });
});
