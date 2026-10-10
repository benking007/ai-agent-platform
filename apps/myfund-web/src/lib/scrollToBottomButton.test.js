import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, it } from 'node:test';

const components = readFileSync(new URL('../styles/components.css', import.meta.url), 'utf8');
// Windows CI checks out CRLF; the effect locator below matches LF source shape.
const chatStream = readFileSync(new URL('../components/ChatStream.jsx', import.meta.url), 'utf8').replace(/\r\n/g, '\n');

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

const mobileQuery = '(max-width: 767px)';
const desktop = components.slice(0, components.indexOf(`@media ${mobileQuery}`));
const mobile = extractAtMediaBlock(components, mobileQuery);
const buttonCss = declarationBlocks(desktop, '.chat-scroll-to-bottom').join('\n');

describe('scroll to bottom button', () => {
  it('renders a labeled button whose visibility inverts isMessageListNearBottom', () => {
    assert.match(chatStream, /className="chat-scroll-to-bottom"/);
    assert.match(chatStream, /aria-label="回到底部"/);
    assert.match(chatStream, /type="button"/);
    assert.match(chatStream, /isMessageListNearBottom\(/);
    assert.match(chatStream, /setShowScrollToBottom\(overflowing && !nearBottom\)/);
    assert.match(chatStream, /MESSAGE_AUTO_SCROLL_THRESHOLD_PX/);
    assert.doesNotMatch(chatStream, /SCROLL_TO_BOTTOM_THRESHOLD/);
    assert.match(chatStream, /onScroll=\{\(event\) => updateAutoFollow\(event\.currentTarget\)\}/);
  });

  it('scrolls the list to the latest message and restores auto-follow', () => {
    assert.match(chatStream, /const scrollMessagesToBottom = useCallback/);
    assert.match(chatStream, /list\.scrollTo\(\{/);
    assert.match(chatStream, /top:\s*list\.scrollHeight/);
    assert.match(chatStream, /autoFollowMessagesRef\.current = true/);
    assert.match(chatStream, /onClick=\{scrollMessagesToBottom\}/);
    assert.match(chatStream, /prefers-reduced-motion: reduce/);
  });

  it('pins the button above the composer with the existing reserve variable', () => {
    assert.ok(buttonCss.length > 0, '.chat-scroll-to-bottom rule should exist');
    assert.match(buttonCss, /position:\s*absolute/);
    assert.match(buttonCss, /bottom:\s*calc\(var\(--composer-space\) \+ 8px\)/);
    assert.doesNotMatch(buttonCss, /bottom:\s*[^;]*(152|140)/);
    const zIndex = decls(desktop, '.chat-scroll-to-bottom', 'z-index').at(-1);
    assert.ok(Number(zIndex) > 5, `z-index should be above sticky user cards, got ${zIndex}`);
    assert.match(components, /@media\s*\(prefers-reduced-motion:\s*reduce\)\s*\{[\s\S]*?\.chat-scroll-to-bottom[\s\S]*?transition:\s*none/);
    assert.match(buttonCss, /background:\s*var\(--card-bg\)/);
    assert.match(buttonCss, /border:\s*1px solid var\(--border\)/);
    assert.match(buttonCss, /box-shadow:\s*var\(--shadow-card\)/);
    assert.match(buttonCss, /border-radius:\s*var\(--radius-pill\)/);
  });

  it('does not change existing frost, content padding, or composer-space values', () => {
    const card = declarationBlocks(desktop, '.msg-user-card').join('\n');
    assert.match(card, /color-mix\(in srgb, var\(--card-bg\) 30%, transparent\)/);
    assert.match(card, /blur\(10px\)/);
    assert.equal(decls(desktop, '.chat-messages-content', 'padding').at(-1), '8px 32px 20px');
    assert.equal(decls(desktop, '.chat-messages-content', 'gap').at(-1), '0');
    assert.equal(decls(mobile, '.chat-messages-content', 'padding').at(-1), '8px 12px 14px');
    assert.equal(decls(mobile, '.chat-messages-content', 'gap').at(-1), '0');
    const desktopStream = declarationBlocks(desktop, '.chat-stream').join('\n');
    const mobileStream = declarationBlocks(mobile, '.chat-stream').join('\n');
    assert.doesNotMatch(desktopStream, /--composer-space:\s*152px/);
    assert.doesNotMatch(mobileStream, /--composer-space:\s*140px/);
    assert.match(desktopStream, /--composer-space:\s*calc\(\s*var\(--composer-height,\s*152px\)\s*\+\s*var\(--composer-offset,\s*0px\)\s*\)/);
    assert.match(mobileStream, /--composer-space:\s*calc\(\s*var\(--composer-height,\s*140px\)\s*\+\s*var\(--composer-offset,\s*10px\)\s*\)/);
  });

  it('observes .chat-composer with ResizeObserver and writes --composer-height', () => {
    assert.match(chatStream, /ResizeObserver/);
    assert.match(chatStream, /composerRef/);
    assert.match(chatStream, /streamRef/);
    assert.match(chatStream, /className="chat-composer" ref=\{composerRef\}/);
    assert.match(chatStream, /setProperty\('--composer-height'/);
    assert.match(chatStream, /getBoundingClientRect\(\)\.height/);
    assert.match(chatStream, /Math\.round/);
    assert.match(chatStream, /observer\.observe\(composer\)/);
    assert.match(chatStream, /observer\.disconnect\(\)/);
    assert.match(chatStream, /if \(!showComposer \|\| !stream \|\| !composer\) return undefined/);
    const measureEffect = chatStream.match(/useLayoutEffect\(\(\) => \{\n    const stream = streamRef\.current;[\s\S]*?\n  \}, \[showComposer\]\);/)?.[0] || '';
    assert.ok(measureEffect.includes("setProperty('--composer-height'"), 'composer measure effect should write --composer-height');
    assert.doesNotMatch(measureEffect, /setInterval/);
    assert.doesNotMatch(measureEffect, /addEventListener\(\s*['"]scroll['"]/);
  });

  it('keeps messages padding and scroll button on a single --composer-space source', () => {
    const messagesCss = declarationBlocks(desktop, '.chat-messages').join('\n');
    assert.match(messagesCss, /padding-bottom:\s*var\(--composer-space\)/);
    assert.match(buttonCss, /bottom:\s*calc\(var\(--composer-space\) \+ 8px\)/);
    assert.doesNotMatch(messagesCss, /padding-bottom:\s*[^;]*(152|140|--composer-height)/);
    assert.doesNotMatch(buttonCss, /bottom:\s*[^;]*(152|140|--composer-height|--composer-offset)/);
  });

  it('lifts the composer by --composer-offset on mobile only', () => {
    const desktopStream = declarationBlocks(desktop, '.chat-stream').join('\n');
    const mobileStream = declarationBlocks(mobile, '.chat-stream').join('\n');
    const composerDesktop = declarationBlocks(desktop, '.chat-composer').join('\n');
    assert.match(desktopStream, /--composer-offset:\s*0px/);
    assert.match(mobileStream, /--composer-offset:\s*10px/);
    assert.doesNotMatch(desktopStream, /--composer-offset:\s*10px/);
    assert.doesNotMatch(mobileStream, /--composer-offset:\s*0px/);
    assert.match(composerDesktop, /bottom:\s*var\(--composer-offset,\s*0px\)/);
    assert.doesNotMatch(composerDesktop, /bottom:\s*0;/);
    assert.equal(decls(mobile, '.chat-composer', 'bottom').length, 0);
  });
});
