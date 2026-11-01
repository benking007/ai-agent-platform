import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';
import { botSharePageText, formatBotShareDate } from './botSharePageStrings.js';
import { publicShareImageUrl, publicShareLinkUrl, publicShareUrlTransform } from './publicShareSafety.js';
import { installPublicShareRobots, removeRedundantPublicH1 } from './publicSharePresentation.js';

const read = (path) => readFileSync(new URL(path, import.meta.url), 'utf8');

test('public share route is outside authentication and management stays within the Bot outlet', () => {
  const app = read('../App.jsx');
  const publicRoute = app.indexOf('path="/share/:token"');
  const authed = app.indexOf('<Route element={<Authed />}');
  assert.ok(publicRoute > 0 && publicRoute < authed);
  assert.match(app, /path="manage\/shares" element=\{<ShareList/);
  const home = read('../pages/manage/BotManageHome.jsx');
  assert.match(home, /to=\{`\/\$\{botId\}\/manage\/shares`\}/);
});

test('public page uses only public snapshot reads and aborts token changes', () => {
  const page = read('../pages/PublicPageShare.jsx');
  assert.match(page, /publicRead\(token, \{ signal: controller\.signal \}\)/);
  assert.match(page, /alive = false; controller\.abort\(\)/);
  assert.match(page, /view\.token === token/);
  assert.doesNotMatch(page, /mybotsApi|BotActivityProvider|Navigate|useNavigate|setToken|shareMessages|onOpenBot/);
  assert.match(page, /\[400, 404, 410\]\.includes/);
});

test('share management cancels stale loads, locks mutations and confirms stop and delete separately', () => {
  const page = read('../pages/manage/ShareList.jsx');
  assert.match(page, /botPageSharesApi\.list\(botId, \{ signal: controller\.signal \}\)/);
  assert.match(page, /controller\.abort\(\); generation\.current \+= 1/);
  assert.match(page, /generation\.current !== gen \|\| actionLock\.current !== lock/);
  assert.match(page, /view\.botId === botId/);
  assert.match(page, /target\.botId !== botId/);
  assert.match(page, /botPageSharesApi\.revoke\(botId, target\.item\.id\)/);
  assert.match(page, /botPageSharesApi\.delete\(botId, target\.item\.id\)/);
  assert.match(page, /<FeatureDialog/);
  assert.match(page, /setNotice\(''\), 4000/);
  assert.match(page, /botPageShareUrl\(item\)/);
  assert.match(page, /window\.requestAnimationFrame/);
});

test('public anchors reject private API paths, relative and executable URLs', () => {
  for (const value of [
    '/api/mybots/1', '/private/1', '../private', '//example.com/page',
    'javascript:alert(1)', 'JaVaScRiPt:alert(1)', 'data:text/html,x', 'file:///etc/passwd',
    'blob:https://example.com/blob', 'mybot://12',
    'https://example.com/api/mybots/1', 'https://example.com/x/api/mybots/1',
    'https://example.com/x/%61pi/mybots/1', 'https://example.com/%252Fapi/mybots/1',
    'https://example.com/uploads/private.md', 'https://user:password@example.com/doc',
    'https://example.com/\nprivate',
  ]) assert.equal(publicShareLinkUrl(value), '', value);
  assert.equal(publicShareLinkUrl('https://example.com/report?x=1'), 'https://example.com/report?x=1');
  assert.equal(publicShareLinkUrl('http://example.com/report'), 'http://example.com/report');
  assert.equal(publicShareLinkUrl('mailto:ops@example.com'), 'mailto:ops@example.com');
  assert.equal(publicShareLinkUrl('#report-heading'), '#report-heading');
});

test('public snapshots never automatically fetch any image, including remote HTTPS pixels', () => {
  for (const value of [
    '/api/mybots/1/uploads/a', 'https://example.com/pixel.png', 'http://127.0.0.1/local',
    'https://example.com/private.png?token=secret', 'data:image/png;base64,a', 'blob:https://example.com/id',
  ]) {
    assert.equal(publicShareImageUrl(value), '', value);
    assert.equal(publicShareUrlTransform(value, 'src'), '', value);
  }
  assert.equal(publicShareUrlTransform('https://example.com/report', 'href'), 'https://example.com/report');
});

test('share text supports both languages and explains deletion does not delete source files', () => {
  assert.equal(botSharePageText('zh', 'title'), '我的分享');
  assert.equal(botSharePageText('en', 'title'), 'My shares');
  assert.match(botSharePageText('zh', 'deleteHint'), /不会删除原 Page/);
  assert.match(botSharePageText('en', 'deleteHint'), /not the original Page/);
  assert.equal(formatBotShareDate('', 'zh'), '');
  assert.equal(formatBotShareDate('not-a-date', 'en'), '');
  assert.ok(formatBotShareDate('2026-10-30T12:00:00Z', 'en'));
});

test('only a redundant leading H1 is removed, preserving all other document content', () => {
  const body = '\n## Details\n\nBody 🙂\n\n# Quarterly report\n\nLater heading must stay.\n';
  assert.equal(removeRedundantPublicH1(`# Quarterly report\n${body}`, 'Quarterly report'), body);
  assert.equal(removeRedundantPublicH1(`\uFEFF\n  # **Quarterly   report** ###\r\n${body}`, 'Quarterly report'), `\uFEFF\n${body}`);
  assert.equal(removeRedundantPublicH1(`Quarterly report\n===\n${body}`, 'Quarterly report'), body);
  for (const source of [
    `# Different report\n${body}`, `## Quarterly report\n${body}`, `    # Quarterly report\n${body}`,
    `A paragraph first.\n\n# Quarterly report\n${body}`, '```\n# Quarterly report\n```',
  ]) assert.equal(removeRedundantPublicH1(source, 'Quarterly report'), source);
  assert.equal(removeRedundantPublicH1('# Quarterly report\nBody'), '# Quarterly report\nBody');
  assert.equal(removeRedundantPublicH1('# AB_C\nBody', 'ABC'), '# AB_C\nBody');
});

test('public robots directive is scoped and restores an existing directive on cleanup', () => {
  function documentStub(initial = null) {
    const nodes = [];
    function meta(attrs = {}) {
      return {
        getAttribute: (key) => attrs[key] ?? null,
        setAttribute(key, value) { attrs[key] = value; },
        removeAttribute(key) { delete attrs[key]; },
        remove() { nodes.splice(nodes.indexOf(this), 1); },
      };
    }
    if (initial) nodes.push(meta(initial));
    return { nodes, head: { querySelector: () => nodes[0] || null, appendChild: (node) => nodes.push(node) }, createElement: () => meta() };
  }
  const fresh = documentStub();
  const cleanup = installPublicShareRobots(fresh);
  assert.equal(fresh.nodes[0].getAttribute('content'), 'noindex, nofollow, noarchive');
  cleanup();
  assert.equal(fresh.nodes.length, 0);
  const existing = documentStub({ name: 'ROBOTS', content: 'index, follow' });
  const restore = installPublicShareRobots(existing);
  assert.equal(existing.nodes[0].getAttribute('content'), 'noindex, nofollow, noarchive');
  restore();
  assert.equal(existing.nodes[0].getAttribute('content'), 'index, follow');
  assert.equal(existing.nodes[0].getAttribute('name'), 'ROBOTS');
  const page = read('../pages/PublicPageShare.jsx');
  assert.match(page, /installPublicShareRobots\(document\)/);
  assert.match(page, /current\.phase === 'unavailable' \? `\$\{botSharePageText/);
});

test('public share page scrolls inside its own column after the document shell is locked', () => {
  const sharesCss = read('../styles/bot-page-shares.css');
  assert.match(sharesCss, /\.public-page-share\s*\{[^}]*height:\s*100dvh/s);
  assert.match(sharesCss, /\.public-page-share\s*\{[^}]*overflow-y:\s*auto/s);
  assert.match(sharesCss, /\.public-page-share\s*\{[^}]*overscroll-behavior:\s*contain/s);
});

test('actual public Markdown SSR renders tables and text without HTML, images or Bot actions', async () => {
  const server = await createServer({
    root: fileURLToPath(new URL('../..', import.meta.url)),
    server: { middlewareMode: true }, appType: 'custom',
  });
  try {
    const { PublicPageMarkdown } = await server.ssrLoadModule('/src/pages/PublicPageShare.jsx');
    const markdown = [
      '# Quarterly report', '', '| Item | Value |', '| --- | --- |', '| Revenue | 42 |', '',
      '![Private chart](/api/mybots/1/uploads/private.png)', '',
      '![Tracking pixel](https://example.com/pixel.png?token=secret)', '',
      '[Unsafe](javascript:alert%281%29) [Private API](https://example.com/x/api/mybots/1)', '',
      '[Normal report](https://example.com/report) [Bot mention](mybot://12)', '',
      '<script>alert("raw-script")</script>', '', '<img src="https://example.com/raw-pixel.png">',
    ].join('\n');
    const html = renderToStaticMarkup(React.createElement(PublicPageMarkdown, { markdown }));
    assert.match(html, /<table>/);
    assert.match(html, /Revenue/);
    assert.match(html, /Private chart/);
    assert.match(html, /Tracking pixel/);
    assert.match(html, /href="https:\/\/example\.com\/report"/);
    assert.match(html, /rel="noopener noreferrer"/);
    assert.match(html, /referrerPolicy="no-referrer"/);
    assert.doesNotMatch(html, /<img|<script|javascript:|raw-script|pixel\.png|mybot:\/\/|<button|\/api\//);
    const deduplicated = renderToStaticMarkup(React.createElement(PublicPageMarkdown, {
      title: 'Quarterly report', markdown: '# Quarterly report\n\n## Details\n\nFull text',
    }));
    assert.doesNotMatch(deduplicated, /<h1/);
    assert.match(deduplicated, /<h2/);
    assert.match(deduplicated, /Full text/);
    const distinct = renderToStaticMarkup(React.createElement(PublicPageMarkdown, {
      title: 'Metadata title', markdown: '# Different content title\n\nFull text',
    }));
    assert.match(distinct, /<h1/);
    assert.match(distinct, /Different content title/);
  } finally {
    await server.close();
  }
});
