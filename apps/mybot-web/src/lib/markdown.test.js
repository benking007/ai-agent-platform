import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { markdownLinkLabel } from './markdownLinks.js';

test('markdownLinkLabel keeps readable link text instead of the raw URL', () => {
  assert.equal(
    markdownLinkLabel('https://www.minimax.cn/news/foo', 'MiniMax 官方公告'),
    'MiniMax 官方公告',
  );
});

test('markdownLinkLabel shortens autolinked URLs to the hostname', () => {
  const href = 'https://www.minimax.cn/news/minimax%E5%8F%91%E5%B8%83';
  assert.equal(markdownLinkLabel(href, href), 'minimax.cn');
  assert.equal(markdownLinkLabel(href, decodeURIComponent(href)), 'minimax.cn');
});

test('markdownLinkLabel clips very long custom labels', () => {
  const long = 'A'.repeat(80);
  assert.equal(markdownLinkLabel('https://example.com', long).length, 56);
  assert.match(markdownLinkLabel('https://example.com', long), /…$/);
});

test('reader markdown styles enlarge section headings and render tables', () => {
  const css = readFileSync(new URL('../styles.css', import.meta.url), 'utf8');
  assert.match(
    css,
    /\.reader-body \.markdown-body h1,\s*\.reader-body \.markdown-body h2\s*\{[^}]*font-size:\s*20px/s,
  );
  assert.match(
    css,
    /\.reader-body \.markdown-body h1,\s*\.reader-body \.markdown-body h2\s*\{[^}]*font-weight:\s*600/s,
  );
  assert.match(
    css,
    /\.reader-body \.markdown-body h3,\s*\.reader-body \.markdown-body h4[\s\S]*font-size:\s*16px/,
  );
  assert.match(css, /\.reader-body \.markdown-body table/);
  assert.match(css, /\.md-link-text[\s\S]*text-decoration:\s*underline/);
});

test('reader body constrains horizontal overflow while pre blocks scroll locally', () => {
  const css = readFileSync(new URL('../styles.css', import.meta.url), 'utf8');
  assert.match(css, /\.reader-body\s*\{[^}]*overflow-x:\s*hidden/s);
  assert.match(css, /\.reader-body\s*\{[^}]*overflow-y:\s*auto/s);
  assert.match(
    css,
    /\.reader-body \.markdown-body\s*\{[^}]*overflow-wrap:\s*anywhere/s,
  );
  assert.match(
    css,
    /\.reader-body \.markdown-body pre\s*\{[^}]*overflow-x:\s*auto/s,
  );
  assert.match(css, /\.reader-body \.markdown-body pre code[\s\S]*white-space:\s*pre/);
});

test('chat bubbles render markdown tables two steps smaller on a white ground', () => {
  const css = readFileSync(new URL('../styles.css', import.meta.url), 'utf8');
  assert.match(
    css,
    /\.bubble\.bot \.markdown-body table\s*\{[^}]*font-size:\s*12px/s,
  );
  assert.match(
    css,
    /\.bubble\.bot \.markdown-body \.md-table-wrap,\s*\.bubble\.bot \.markdown-body table,\s*\.bubble\.bot \.markdown-body thead,\s*\.bubble\.bot \.markdown-body tbody,\s*\.bubble\.bot \.markdown-body tr,\s*\.bubble\.bot \.markdown-body th,\s*\.bubble\.bot \.markdown-body td\s*\{[^}]*background:\s*#fff/s,
  );
  assert.match(
    css,
    /\.bubble\.bot \.markdown-body th,\s*\.bubble\.bot \.markdown-body td\s*\{[^}]*background:\s*#fff/s,
  );
  assert.doesNotMatch(css, /\.bubble\.bot \.markdown-body table\s*\{[^}]*font-size:\s*var\(--thread-body\)/s);
  assert.match(css, /\.reader-body \.markdown-body table\s*\{[^}]*font-size:\s*14px/s);
  assert.match(css, /\.reader-body \.markdown-body th\s*\{[^}]*background:\s*#f8f9fb/s);
});

test('chat and peer thread share the markdown renderer module', () => {
  const chat = readFileSync(new URL('../pages/Chat.jsx', import.meta.url), 'utf8');
  const peer = readFileSync(new URL('../components/PeerThread.jsx', import.meta.url), 'utf8');
  const markdown = readFileSync(new URL('./markdown.jsx', import.meta.url), 'utf8');
  assert.match(chat, /from '\.\.\/lib\/markdown\.jsx'/);
  assert.match(peer, /from '\.\.\/lib\/markdown\.jsx'/);
  assert.match(markdown, /remarkGfm/);
  assert.match(markdown, /components={components}/);
  assert.match(markdown, /withHeadingIds/);
});
