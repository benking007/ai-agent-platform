import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, it } from 'node:test';

const prose = readFileSync(new URL('../styles/prose.css', import.meta.url), 'utf8');
const tokens = readFileSync(new URL('../styles/tokens.css', import.meta.url), 'utf8');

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

function lastDecl(cssText, wantedSelector, prop) {
  const values = declarationBlocks(cssText, wantedSelector)
    .map((block) => block.match(new RegExp(`${prop.replace(/[-]/g, '\\-')}:\\s*([^;]+);`))?.[1]?.trim())
    .filter(Boolean);
  return values.at(-1) ?? null;
}

describe('prose typography — DeepSeek spec', () => {
  it('sets body text to 16px / 28px / 400', () => {
    assert.equal(lastDecl(prose, '.markdown-body', 'font-size'), '16px');
    assert.equal(lastDecl(prose, '.markdown-body', 'line-height'), '28px');
    assert.equal(lastDecl(prose, '.markdown-body', 'font-weight'), '400');
  });

  it('uses heading scale 22 / 20 / 18 / 16 / 14 with matching line-heights', () => {
    assert.equal(lastDecl(prose, '.markdown-body h1', 'font-size'), '22px');
    assert.equal(lastDecl(prose, '.markdown-body h1', 'line-height'), '32px');
    assert.equal(lastDecl(prose, '.markdown-body h2', 'font-size'), '20px');
    assert.equal(lastDecl(prose, '.markdown-body h2', 'line-height'), '30px');
    assert.equal(lastDecl(prose, '.markdown-body h3', 'font-size'), '18px');
    assert.equal(lastDecl(prose, '.markdown-body h3', 'line-height'), '28px');
    assert.equal(lastDecl(prose, '.markdown-body h4', 'font-size'), '16px');
    assert.equal(lastDecl(prose, '.markdown-body h4', 'line-height'), '28px');
    assert.equal(lastDecl(prose, '.markdown-body h5', 'font-size'), '14px');
    assert.equal(lastDecl(prose, '.markdown-body h6', 'font-size'), '14px');
  });

  it('sets h1–h3 margin 32px 0 16px and h4–h6 margin 16px 0', () => {
    assert.equal(lastDecl(prose, '.markdown-body h1', 'margin'), '32px 0 16px');
    assert.equal(lastDecl(prose, '.markdown-body h2', 'margin'), '32px 0 16px');
    assert.equal(lastDecl(prose, '.markdown-body h3', 'margin'), '32px 0 16px');
    assert.equal(lastDecl(prose, '.markdown-body h4', 'margin'), '16px 0');
    assert.equal(lastDecl(prose, '.markdown-body h5', 'margin'), '16px 0');
  });

  it('sets paragraph and list spacing per spec', () => {
    assert.equal(lastDecl(prose, '.markdown-body p', 'margin'), '16px 0');
    assert.equal(lastDecl(prose, '.markdown-body ul', 'margin'), '16px 0');
    assert.equal(lastDecl(prose, '.markdown-body ol', 'margin'), '16px 0');
    assert.equal(lastDecl(prose, '.markdown-body ul', 'padding-left'), '18px');
    assert.equal(lastDecl(prose, '.markdown-body ol', 'padding-left'), '18px');
    assert.equal(lastDecl(prose, '.markdown-body li', 'margin'), '6px 0');
  });

  it('sets inline code to .875em / 22px, 0 5px, 6px radius', () => {
    assert.equal(lastDecl(prose, '.markdown-body code', 'font-size'), '.875em');
    assert.equal(lastDecl(prose, '.markdown-body code', 'line-height'), '22px');
    assert.equal(lastDecl(prose, '.markdown-body code', 'padding'), '0 5px');
    assert.equal(lastDecl(prose, '.markdown-body code', 'border-radius'), '6px');
  });

  it('sets code block to 13px / 22px with pre margin 16px 0', () => {
    assert.equal(lastDecl(prose, '.markdown-body pre code', 'font-size'), '13px');
    assert.equal(lastDecl(prose, '.markdown-body pre code', 'line-height'), '22px');
    assert.equal(lastDecl(prose, '.markdown-body pre', 'margin'), '16px 0');
  });

  it('sets blockquote padding-left 14px and 2px left border', () => {
    assert.equal(lastDecl(prose, '.markdown-body blockquote', 'padding-left'), '14px');
    assert.equal(lastDecl(prose, '.markdown-body blockquote', 'border-left'), '2px solid var(--border)');
  });

  it('sets table body to 15px / 25px without cell width caps', () => {
    assert.equal(lastDecl(prose, '.markdown-body table', 'font-size'), '15px');
    assert.equal(lastDecl(prose, '.markdown-body table', 'line-height'), '25px');
    assert.ok(!prose.includes('min-width: 100px'), 'prose.css must not cap table cells with min-width: 100px');
    assert.ok(!prose.includes('max-width: min(30vw'), 'prose.css must not cap table cells with max-width: min(30vw');
  });

  it('prefixes --font-family with Inter and avoids web font / network imports', () => {
    const family = lastDecl(tokens, ':root', '--font-family');
    assert.ok(family, '--font-family should be defined');
    assert.match(family, /^'Inter'/);
    assert.ok(!/https?:\/\//.test(family), 'no external font URL in --font-family');
    assert.ok(!tokens.includes('@font-face'), 'no @font-face');
    assert.ok(!tokens.includes('@import'), 'no @import');
  });

  it('defines --font-family-code starting with Menlo and keeping CJK fallback', () => {
    const code = lastDecl(tokens, ':root', '--font-family-code');
    assert.ok(code, '--font-family-code should be defined');
    assert.match(code, /^Menlo/);
    assert.match(code, /monospace/);
    assert.match(code, /'PingFang SC'/);
  });
});
