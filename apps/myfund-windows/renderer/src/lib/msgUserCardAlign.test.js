import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, it } from 'node:test';

const components = readFileSync(new URL('../styles/components.css', import.meta.url), 'utf8');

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

describe('user message card aligns with composer', () => {
  it('lets .msg-user stretch naturally without negative horizontal margins', () => {
    const userBlocks = declarationBlocks(components, '.msg-user');
    assert.ok(userBlocks.length >= 1, '.msg-user rule should exist');
    assert.match(userBlocks[0], /max-width:\s*100%/);
    assert.doesNotMatch(userBlocks[0], /margin-left:\s*-8px/);
    assert.doesNotMatch(userBlocks[0], /margin-right:\s*-8px/);
    assert.doesNotMatch(userBlocks[0], /max-width:\s*calc\(100% \+ 16px\)/);

    const cardPaddings = decls(components, '.msg-user-card-content', 'padding');
    assert.ok(cardPaddings.includes('13px 16px'));

    const contentPaddings = decls(components, '.chat-messages-content', 'padding');
    assert.ok(contentPaddings.includes('8px 32px 20px'));
    assert.ok(contentPaddings.includes('8px 12px 14px'));
  });
});
