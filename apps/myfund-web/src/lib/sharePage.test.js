import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dictionaries } from './i18n.js';
import {
  describeShareMessage,
  normalizeShareMessages,
  resolveShareView,
  shareHomeHref,
  shouldShowThink,
  thinkText,
} from './sharePage.js';

const page = readFileSync(new URL('../pages/SharePage.jsx', import.meta.url), 'utf8');
const css = readFileSync(new URL('../styles/share-page.css', import.meta.url), 'utf8');
const app = readFileSync(new URL('../App.jsx', import.meta.url), 'utf8');
const api = readFileSync(new URL('../api/shareApi.js', import.meta.url), 'utf8');

describe('share page helpers', () => {
  it('normalizes messages and keeps think text for assistant turns', () => {
    const messages = normalizeShareMessages([
      { role: 'user', content: '估值怎么样' },
      { role: 'assistant', content: '**谨慎**', think: ' 先比同类  ' },
      { role: 'system', content: 'ignore' },
      null,
    ]);
    assert.deepEqual(messages, [
      { role: 'user', content: '估值怎么样', think: '' },
      { role: 'assistant', content: '**谨慎**', think: '先比同类' },
    ]);
    assert.equal(thinkText({ think: '  ' }), '');
    assert.equal(shouldShowThink(messages[0]), false);
    assert.equal(shouldShowThink(messages[1]), true);
    assert.deepEqual(describeShareMessage(messages[1]), {
      role: 'assistant',
      showThink: true,
      thinkCollapsedByDefault: true,
      renderMarkdown: true,
    });
  });

  it('maps fetch success / 404 / loading to page views', () => {
    assert.equal(resolveShareView({ loading: true }), 'loading');
    assert.equal(resolveShareView({ loading: false, error: true }), 'not_found');
    assert.equal(resolveShareView({ loading: false, share: null }), 'not_found');
    assert.equal(resolveShareView({
      loading: false,
      share: { token: 'abc', messages: [] },
    }), 'ready');
  });

  it('continues on the myfund home path, not /login', () => {
    assert.equal(shareHomeHref({ origin: 'https://myfund.work', href: 'https://myfund.work/share/abc' }), '/');
    assert.equal(shareHomeHref(null), '/');
    assert.doesNotMatch(shareHomeHref({ origin: 'https://myfund.work', href: 'https://myfund.work/share/x' }), /login/);
  });
});

describe('share page structure', () => {
  it('renders brand, disclaimer, markdown, and collapsed think', () => {
    assert.match(page, /<LogoMark className="share-logo-mark" \/>/);
    assert.match(page, /t\('share\.badge'\)/);
    assert.match(page, /t\('share\.disclaimer'\)/);
    assert.match(page, /ReactMarkdown remarkPlugins=\{\[remarkGfm\]\}/);
    assert.match(page, /className="msg-body markdown-body"/);
    assert.match(page, /useState\(false\)/);
    assert.match(page, /data-testid="share-think-toggle"/);
    assert.match(page, /t\('share\.thought'\)/);
    assert.match(page, /data-testid="share-think-body"/);
    assert.match(page, /shareApi\.publicGet\(token\)/);
    assert.match(page, /function UserBubble/);
    assert.match(page, /t\('share\.expand'\)/);
    assert.match(page, /t\('share\.collapse'\)/);
    assert.match(page, /useLayoutEffect/);
    assert.doesNotMatch(page, /share-title/);
    assert.match(css, /-webkit-line-clamp:\s*4/);
    assert.match(css, /\.share-continue\s*\{[^}]*left:\s*50%/);
    assert.match(css, /translateX\(-50%\)/);
    assert.doesNotMatch(css, /\.share-title\s*\{/);
  });

  it('renders 404 fallback and a floating continue control', () => {
    assert.match(page, /data-testid="share-not-found"/);
    assert.match(page, /t\('share\.notFound'\)/);
    assert.match(page, /<svg className="share-404-icon"/);
    assert.match(page, /t\('share\.backHome'\)/);
    assert.match(page, /data-testid="share-continue"/);
    assert.match(page, /shareHomeHref\(\)/);
    assert.match(page, /t\('share\.continue'\)/);
    assert.match(css, /\.share-continue\s*\{[^}]*position:\s*fixed/);
    assert.match(css, /\.share-continue:hover/);
    assert.match(css, /--share-max:\s*800px/);
  });

  it('registers /share/:token as a public lazy route', () => {
    assert.match(app, /lazy\(\(\) => import\('\.\/pages\/SharePage\.jsx'\)\)/);
    const routes = app.slice(app.indexOf('<Routes>'), app.indexOf('</Routes>'));
    const shareIdx = routes.indexOf('path="/share/:token"');
    const shareEnd = routes.indexOf('/>', shareIdx) + 2;
    const firstAuth = routes.indexOf('RequireAuth');
    assert.ok(shareIdx > 0, 'missing public share route');
    assert.ok(shareIdx < firstAuth, 'share route must sit outside RequireAuth');
    assert.doesNotMatch(routes.slice(shareIdx, shareEnd), /RequireAuth/);
    assert.match(api, /auth:\s*false/);
    assert.match(api, /\/public\/share\//);
  });
});

describe('share i18n', () => {
  it('keeps zh/en share keys paired', () => {
    const keys = Object.keys(dictionaries.zh).filter((key) => key.startsWith('share.'));
    assert.deepEqual(keys, [
      'share.badge',
      'share.disclaimer',
      'share.thought',
      'share.continue',
      'share.expand',
      'share.collapse',
      'share.notFound',
      'share.backHome',
    ]);
    keys.forEach((key) => assert.equal(typeof dictionaries.en[key], 'string', key));
    assert.equal(dictionaries.zh['share.badge'], '来自分享的对话');
    assert.equal(dictionaries.zh['share.notFound'], '分享不存在或已关闭');
  });
});
