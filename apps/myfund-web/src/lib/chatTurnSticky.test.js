import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, it } from 'node:test';

const components = readFileSync(new URL('../styles/components.css', import.meta.url), 'utf8');
const chatStream = readFileSync(new URL('../components/ChatStream.jsx', import.meta.url), 'utf8');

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

function extractFunction(source, name) {
  const start = source.indexOf(`function ${name}`);
  assert.ok(start >= 0, `${name} should exist in ChatStream.jsx`);
  let depth = 0;
  let started = false;
  for (let i = start; i < source.length; i += 1) {
    if (source[i] === '{') {
      depth += 1;
      started = true;
    } else if (source[i] === '}') {
      depth -= 1;
      if (started && depth === 0) return source.slice(start, i + 1);
    }
  }
  throw new Error(`unclosed function ${name}`);
}

const groupMessagesIntoTurns = new Function(`${extractFunction(chatStream, 'groupMessagesIntoTurns')}; return groupMessagesIntoTurns;`)();
const mobileQuery = '(max-width: 767px)';
const desktop = components.slice(0, components.indexOf(`@media ${mobileQuery}`));
const mobile = extractAtMediaBlock(components, mobileQuery);

describe('chat turn sticky', () => {
  it('groups a user message with the following assistants into one chat-turn', () => {
    const turns = groupMessagesIntoTurns([
      { role: 'user', content: 'q1' },
      { role: 'assistant', content: 'a1' },
      { role: 'assistant', content: 'a1b' },
      { role: 'user', content: 'q2' },
      { role: 'assistant', content: 'a2' },
    ]);
    assert.equal(turns.length, 2);
    assert.deepEqual(turns[0].items.map((item) => [item.message.role, item.index]), [
      ['user', 0],
      ['assistant', 1],
      ['assistant', 2],
    ]);
    assert.deepEqual(turns[1].items.map((item) => [item.message.role, item.index]), [
      ['user', 3],
      ['assistant', 4],
    ]);
  });

  it('keeps leading assistants without a user as their own turn', () => {
    const turns = groupMessagesIntoTurns([
      { role: 'assistant', content: 'orphan-1' },
      { role: 'assistant', content: 'orphan-2' },
      { role: 'user', content: 'q' },
      { role: 'assistant', content: 'a' },
    ]);
    assert.equal(turns.length, 2);
    assert.deepEqual(turns[0].items.map((item) => [item.message.role, item.index]), [
      ['assistant', 0],
      ['assistant', 1],
    ]);
    assert.deepEqual(turns[1].items.map((item) => [item.message.role, item.index]), [
      ['user', 2],
      ['assistant', 3],
    ]);
  });

  it('renders chat-turn wrappers while keeping original message indexes and keys', () => {
    assert.match(chatStream, /<section key=\{`turn-\$\{turnIndex\}`\} className="chat-turn" data-turn-index=\{turnIndex\}>/);
    assert.match(chatStream, /groupMessagesIntoTurns\(messages\)/);
    assert.match(chatStream, /key=\{`user-\$\{i\}`\}/);
    assert.match(chatStream, /key=\{`assistant-\$\{i\}`\}/);
    assert.match(chatStream, /isCurrent=\{i === currentUserIndex\}/);
    assert.match(chatStream, /registerCard=\{registerUserCard\}/);
    assert.match(chatStream, /userCardRefs\.current\.get\(currentUserIndex\)/);
    assert.match(chatStream, /expandedUserIndex === i/);
    assert.doesNotMatch(chatStream, /messages\.map\(\(m, i\) => \(/);
  });

  it('makes every turn user message sticky via .chat-turn .msg-user', () => {
    const blocks = declarationBlocks(desktop, '.chat-turn .msg-user');
    assert.ok(blocks.length >= 1, '.chat-turn .msg-user rule should exist');
    const joined = blocks.join('\n');
    assert.match(joined, /position:\s*sticky/);
    assert.match(joined, /top:\s*var\(--current-turn-sticky-top/);
    assert.match(joined, /z-index:\s*5/);
    assert.match(joined, /overflow-anchor:\s*none/);
    assert.doesNotMatch(joined, /color-mix\(/);
  });

  it('does not enlarge .msg-user-card frost opacity or blur', () => {
    const blocks = declarationBlocks(desktop, '.msg-user-card');
    assert.ok(blocks.length >= 1, '.msg-user-card rule should exist');
    const joined = blocks.join('\n');
    assert.match(joined, /color-mix\(in srgb, var\(--card-bg\) 30%, transparent\)/);
    assert.match(joined, /-webkit-backdrop-filter:\s*blur\(10px\) saturate\(160%\)/);
    assert.match(joined, /(?<!-webkit-)backdrop-filter:\s*blur\(10px\) saturate\(160%\)/);
    assert.doesNotMatch(joined, /color-mix\(in srgb, var\(--card-bg\) (?:[4-9]\d|[1-9]\d{2,})%,/);
    assert.doesNotMatch(joined, /blur\((?:1[1-9]|[2-9]\d+)px\)/);
  });

  it('moves the original 20px / 16px gap onto .chat-turn so content does not double-space', () => {
    assert.equal(decls(desktop, '.chat-messages-content', 'gap').at(-1), '0');
    assert.equal(decls(desktop, '.chat-turn', 'gap').at(-1), '20px');
    assert.equal(decls(desktop, '.chat-turn + .chat-turn', 'margin-top').at(-1), '20px');
    assert.equal(decls(mobile, '.chat-messages-content', 'gap').at(-1), '0');
    assert.equal(decls(mobile, '.chat-turn', 'gap').at(-1), '16px');
    assert.equal(decls(mobile, '.chat-turn + .chat-turn', 'margin-top').at(-1), '16px');
  });

  it('does not put overflow/transform/filter on the sticky ancestors', () => {
    const content = declarationBlocks(desktop, '.chat-messages-content').join('\n');
    const turn = declarationBlocks(desktop, '.chat-turn').join('\n');
    assert.doesNotMatch(content, /overflow\s*:/);
    assert.doesNotMatch(content, /transform\s*:/);
    assert.doesNotMatch(content, /(?<!backdrop-)filter\s*:/);
    assert.doesNotMatch(turn, /overflow\s*:/);
    assert.doesNotMatch(turn, /transform\s*:/);
    assert.doesNotMatch(turn, /(?<!backdrop-)filter\s*:/);
  });

  it('keeps composer reserve and scrollbar gutters on .chat-messages', () => {
    const blocks = declarationBlocks(desktop, '.chat-messages');
    assert.ok(blocks.length >= 1, '.chat-messages rule should exist');
    const joined = blocks.join('\n');
    assert.match(joined, /padding-bottom:\s*var\(--composer-space\)/);
    assert.match(joined, /scrollbar-gutter:\s*stable both-edges/);
  });
});
