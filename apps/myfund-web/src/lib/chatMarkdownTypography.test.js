import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, it } from 'node:test';

const css = readFileSync(new URL('../styles/components.css', import.meta.url), 'utf8');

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

function lastFontSize(cssText, wantedSelector) {
  const sizes = declarationBlocks(cssText, wantedSelector)
    .map((block) => block.match(/font-size:\s*([^;]+);/)?.[1]?.trim())
    .filter(Boolean);
  return sizes.at(-1) ?? null;
}

describe('chat stream markdown typography', () => {
  it('keeps user message text at 14px', () => {
    assert.equal(lastFontSize(css, '.msg-user-text'), '14px');
    assert.equal(lastFontSize(css, '.msg-user-text-measure'), '14px');
  });

  it('tightens chat-scoped markdown body to 14px and headings to 15px', () => {
    assert.equal(lastFontSize(css, '.chat-stream .markdown-body'), '14px');
    assert.equal(lastFontSize(css, '.chat-stream .msg-body.markdown-body'), '14px');
    for (const heading of [
      '.chat-stream .markdown-body h1',
      '.chat-stream .markdown-body h2',
      '.chat-stream .markdown-body h3',
      '.chat-stream .markdown-body h4',
      '.chat-stream .markdown-body h5',
      '.chat-stream .markdown-body h6',
    ]) {
      assert.equal(lastFontSize(css, heading), '15px', heading);
    }
  });

  it('leaves the global markdown-body scale unchanged', () => {
    assert.equal(lastFontSize(css, '.markdown-body'), '15px');
    assert.equal(lastFontSize(css, '.msg-body.markdown-body'), '15px');
    assert.equal(lastFontSize(css, '.markdown-body h1'), '20px');
    assert.equal(lastFontSize(css, '.markdown-body h2'), '18px');
    assert.equal(lastFontSize(css, '.markdown-body h3'), '16px');
    assert.equal(lastFontSize(css, '.markdown-body h4'), '15px');
    assert.equal(lastFontSize(css, '.markdown-body h5'), '14px');
    assert.equal(lastFontSize(css, '.markdown-body h6'), '14px');
    assert.equal(lastFontSize(css, '.markdown-body'), lastFontSize(css, '.msg-body.markdown-body'));
  });
});
