import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const css = readFileSync(new URL('../styles.css', import.meta.url), 'utf8');
const share = readFileSync(new URL('../styles/share-dialog.css', import.meta.url), 'utf8');
const chat = readFileSync(new URL('../pages/Chat.jsx', import.meta.url), 'utf8');
const peer = readFileSync(new URL('../components/PeerThread.jsx', import.meta.url), 'utf8');
const i18n = readFileSync(new URL('./i18n.js', import.meta.url), 'utf8');

function darkBlock() {
  const start = css.indexOf('html[data-theme="dark"] {');
  const end = css.indexOf('\n}', start);
  assert.ok(start >= 0 && end > start);
  return css.slice(start, end);
}

/*
手测路径（浅色 / 深色 / 跟随系统都走左下角「我的」）：
1. 聊天里点开一条带页卡的回答。按下页卡时标题和摘要仍可读，不能变成白底浅字。
2. 阅读器加载中：骨架条是浅灰层次，不是大块白条；关闭/分享圆钮的图标看得清；底部类型文案中文是「页面」、英文是 Page。
3. 连接应用：未选分类、选中分类、Connect / Manage 在两种主题下都不是白字白底或黑字黑底。
4. 分享勾选、左栏「我的」菜单、记忆警告条、资料库悬停卡同样切一次。
*/

test('page card press, reader chrome, and filled buttons keep contrast in both themes', () => {
  const dark = darkBlock();
  assert.match(css, /--press:\s*#f3f4f6/);
  assert.match(css, /--raised:\s*#ffffff/);
  assert.match(css, /--chip:\s*#ffffff/);
  assert.match(css, /--on-ink:\s*#ffffff/);
  assert.match(css, /--on-accent:\s*#ffffff/);
  assert.match(css, /--skeleton:\s*#e6e8ee/);
  assert.match(dark, /--press:\s*#323844/);
  assert.match(dark, /--raised:\s*#1c1f26/);
  assert.match(dark, /--chip:\s*#2a2e36/);
  assert.match(dark, /--on-ink:\s*#101114/);
  assert.match(dark, /--on-accent:\s*var\(--on-brand\)/);
  assert.match(dark, /--skeleton:\s*#5c6370/);
  assert.match(css, /\.page-card-foot-sub\s*\{[^}]*color:\s*var\(--muted\)/s);
  assert.match(dark, /--user:\s*#3a404a/);
  assert.match(css, /\.page-card:active\s*\{[^}]*background:\s*var\(--press\)/);
  assert.doesNotMatch(css, /\.page-card:active\s*\{[^}]*#[0-9a-fA-F]{3,8}/);
  assert.match(css, /button\s*\{[^}]*appearance:\s*none/s);
  assert.match(css, /\.reader-chip-btn\s*\{[^}]*background:\s*var\(--chip\)/s);
  assert.match(css, /\.reader-chip-btn\s*\{[^}]*color:\s*var\(--thread-ink\)/s);
  assert.match(css, /\.reader-skeleton-bar\s*\{[^}]*background:\s*var\(--skeleton\)/s);
  assert.match(css, /\.reader-skeleton-foot\s*\{[^}]*border-top:\s*1px solid var\(--skeleton-line\)/s);
  assert.match(share, /\.btn-primary\s*\{[^}]*background:\s*var\(--accent\)/s);
  assert.match(share, /\.btn-primary\s*\{[^}]*color:\s*var\(--on-accent\)/s);
  assert.match(share, /\.share-turn\s*\{[^}]*background:\s*var\(--raised\)/s);
  assert.match(css, /\.connector-chip\s*\{[^}]*background:\s*var\(--chip\)/s);
  assert.match(css, /\.connector-chip\.on\s*\{[^}]*color:\s*var\(--on-brand\)/s);
  assert.match(css, /\.primary\s*\{[^}]*color:\s*var\(--on-accent\)/s);
  assert.match(css, /\.send\.on\s*\{[^}]*color:\s*var\(--on-accent\)/s);
});

test('page type label comes from chat.page in both chat and peer cards', () => {
  assert.match(i18n, /'chat\.page': '页面'/);
  assert.match(i18n, /'chat\.page': 'Page'/);
  for (const source of [chat, peer]) {
    assert.match(source, /t\('chat\.page'\)/);
    assert.equal(source.includes('>Page<'), false);
    assert.equal(source.includes('>页面<'), false);
    assert.match(source, /fill="var\(--doc-paper\)"/);
    assert.match(source, /stroke="var\(--doc-stroke\)"/);
  }
});
