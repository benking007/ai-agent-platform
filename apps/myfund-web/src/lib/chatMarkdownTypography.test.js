import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, it } from 'node:test';

const components = readFileSync(new URL('../styles/components.css', import.meta.url), 'utf8');
const prose = readFileSync(new URL('../styles/prose.css', import.meta.url), 'utf8');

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

describe('chat stream markdown typography', () => {
  it('keeps user message text at 14px', () => {
    assert.equal(lastDecl(components, '.msg-user-text', 'font-size'), '14px');
    assert.equal(lastDecl(components, '.msg-user-text-measure', 'font-size'), '14px');
  });

  it('renders chat assistant body at DeepSeek 16px / 28px', () => {
    assert.equal(lastDecl(prose, '.markdown-body', 'font-size'), '16px');
    assert.equal(lastDecl(prose, '.msg-body.markdown-body', 'font-size'), '16px');
    assert.equal(lastDecl(prose, '.markdown-body', 'line-height'), '28px');
  });

  it('applies the DeepSeek heading scale 22 / 20 / 18 / 16 / 14', () => {
    assert.equal(lastDecl(prose, '.markdown-body h1', 'font-size'), '22px');
    assert.equal(lastDecl(prose, '.markdown-body h2', 'font-size'), '20px');
    assert.equal(lastDecl(prose, '.markdown-body h3', 'font-size'), '18px');
    assert.equal(lastDecl(prose, '.markdown-body h4', 'font-size'), '16px');
    assert.equal(lastDecl(prose, '.markdown-body h5', 'font-size'), '14px');
    assert.equal(lastDecl(prose, '.markdown-body h6', 'font-size'), '14px');
  });

  it('keeps plain-text .msg-body aligned with markdown body', () => {
    assert.equal(lastDecl(components, '.msg-body', 'font-size'), '16px');
    assert.equal(lastDecl(components, '.msg-body', 'line-height'), '28px');
  });
});
