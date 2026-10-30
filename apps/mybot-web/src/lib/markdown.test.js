import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { markdownLinkLabel, remarkMailtoEmails, splitEmailSegments } from './markdownLinks.js';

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

test('chat bubbles render markdown tables two steps smaller on a theme ground', () => {
  const css = readFileSync(new URL('../styles.css', import.meta.url), 'utf8');
  assert.match(
    css,
    /\.bubble\.bot \.markdown-body table\s*\{[^}]*font-size:\s*12px/s,
  );
  assert.match(
    css,
    /\.bubble\.bot \.markdown-body \.md-table-wrap,\s*\.bubble\.bot \.markdown-body table,\s*\.bubble\.bot \.markdown-body thead,\s*\.bubble\.bot \.markdown-body tbody,\s*\.bubble\.bot \.markdown-body tr,\s*\.bubble\.bot \.markdown-body th,\s*\.bubble\.bot \.markdown-body td\s*\{[^}]*background:\s*var\(--table-bg\)/s,
  );
  assert.match(
    css,
    /\.bubble\.bot \.markdown-body th,\s*\.bubble\.bot \.markdown-body td\s*\{[^}]*background:\s*var\(--table-bg\)/s,
  );
  assert.doesNotMatch(css, /\.bubble\.bot \.markdown-body table\s*\{[^}]*font-size:\s*var\(--thread-body\)/s);
  assert.match(css, /\.reader-body \.markdown-body table\s*\{[^}]*font-size:\s*14px/s);
  assert.match(css, /\.reader-body \.markdown-body th\s*\{[^}]*background:\s*var\(--table-head\)/s);
  assert.match(css, /--table-bg:\s*#ffffff/);
  assert.match(css, /html\[data-theme="dark"\]\s*\{[^}]*--table-bg:\s*#1c1f26/s);
});

test('mailto labels keep the address and a custom label', () => {
  assert.equal(markdownLinkLabel('mailto:ops@example.com', 'ops@example.com'), 'ops@example.com');
  assert.equal(markdownLinkLabel('mailto:ops@example.com?subject=Hi', 'ops@example.com'), 'ops@example.com');
  assert.equal(markdownLinkLabel('mailto:ada@example.com', 'Ada'), 'Ada');
});

test('plain text and remark text nodes turn emails into mailto links', () => {
  assert.deepEqual(splitEmailSegments('还没写完'), [{ type: 'text', value: '还没写完' }]);
  assert.deepEqual(splitEmailSegments('写信给 ops@example.com。'), [
    { type: 'text', value: '写信给 ' },
    { type: 'email', value: 'ops@example.com' },
    { type: 'text', value: '。' },
  ]);
  assert.deepEqual(splitEmailSegments('联系ops@example.com谢谢'), [
    { type: 'text', value: '联系' },
    { type: 'email', value: 'ops@example.com' },
    { type: 'text', value: '谢谢' },
  ]);
  assert.deepEqual(splitEmailSegments('见 mailto:ops@example.com'), [
    { type: 'text', value: '见 ' },
    { type: 'email', value: 'ops@example.com' },
  ]);

  const tree = {
    type: 'root',
    children: [
      {
        type: 'paragraph',
        children: [
          { type: 'text', value: '邮箱 ops@example.com 与 ' },
          { type: 'inlineCode', value: 'a@b.com' },
          { type: 'text', value: ' 还有' },
        ],
      },
      {
        type: 'link',
        url: 'mailto:kept@example.com',
        children: [{ type: 'text', value: 'kept@example.com' }],
      },
    ],
  };
  remarkMailtoEmails()(tree);
  const linked = tree.children[0].children.find((node) => node.type === 'link');
  const code = tree.children[0].children.find((node) => node.type === 'inlineCode');
  assert.equal(linked.url, 'mailto:ops@example.com');
  assert.equal(linked.children[0].value, 'ops@example.com');
  assert.equal(code.value, 'a@b.com');
  assert.equal(tree.children[1].url, 'mailto:kept@example.com');
  assert.equal(tree.children[1].children.length, 1);
});

test('chat bubbles open the line rhythm and soften markers, chips, and links', () => {
  const css = readFileSync(new URL('../styles.css', import.meta.url), 'utf8');
  assert.match(css, /--thread-chat-leading:\s*1\.5;/);
  assert.match(css, /--thread-chip:\s*#e6e6ea/);
  assert.doesNotMatch(css, /--thread-chip-line/);
  assert.doesNotMatch(
    css,
    /\.bubble\.bot \.markdown-body :not\(pre\) > code\s*\{[^}]*box-shadow/s,
  );
  assert.match(css, /--thread-marker:\s*#a1a1a6/);
  assert.match(css, /\.bubble\s*\{[^}]*text-autospace:\s*ideograph-alpha ideograph-numeric/s);
  assert.match(css, /\.bubble\.bot \.markdown-body p\s*\{[^}]*margin:\s*0 0 10px/s);
  assert.match(css, /\.bubble\.bot \.markdown-body li\s*\{[^}]*margin:\s*8px 0/s);
  assert.match(
    css,
    /\.bubble\.bot \.markdown-body li::marker\s*\{[^}]*color:\s*var\(--thread-marker\)/s,
  );
  assert.match(
    css,
    /\.bubble\.bot \.markdown-body :not\(pre\) > code\s*\{[^}]*background:\s*var\(--thread-chip\)/s,
  );
  assert.match(
    css,
    /\.bubble\.bot \.markdown-body :not\(pre\) > code\s*\{[^}]*box-decoration-break:\s*clone/s,
  );
  assert.match(
    css,
    /\.bubble \.markdown-body \.md-link-text\s*\{[^}]*text-decoration-color:\s*currentColor/s,
  );
  assert.match(
    css,
    /\.bubble \.markdown-body a\.md-link-mail,\s*\.bubble\.user a\.md-link-mail\s*\{[^}]*color:\s*var\(--thread-link\)/s,
  );
  assert.match(css, /\.bubble\.user a\.md-link-mail\s*\{[^}]*color:\s*currentColor/s);
});

test('chat and peer thread share the markdown renderer module', () => {
  const chat = readFileSync(new URL('../pages/Chat.jsx', import.meta.url), 'utf8');
  const peer = readFileSync(new URL('../components/PeerThread.jsx', import.meta.url), 'utf8');
  const markdown = readFileSync(new URL('./markdown.jsx', import.meta.url), 'utf8');
  assert.match(chat, /from '\.\.\/lib\/markdown\.jsx'/);
  assert.match(peer, /from '\.\.\/lib\/markdown\.jsx'/);
  assert.match(markdown, /remarkGfm/);
  assert.match(markdown, /remarkMailtoEmails/);
  assert.match(markdown, /repairCjkEmphasisFlanking/);
  assert.match(markdown, /md-link-mail/);
  assert.match(markdown, /function MarkdownAnchor\(\{ href, children, node: _node/);
  assert.match(markdown, /PlainTextWithEmails/);
  assert.match(chat, /PlainTextWithEmails/);
  assert.match(markdown, /components={components}/);
  assert.match(markdown, /withHeadingIds/);
});
