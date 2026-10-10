const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const read = file => fs.readFileSync(path.join(__dirname, '../../myfund-web/src/', file), 'utf8');
test('Windows model names are weak dropdown labels without changing API keys', async () => {
  const { desktopModelLabel } = await import('../../myfund-web/src/desktop/modelLabels.js');
  assert.equal(desktopModelLabel({ value: 'flash' }), '快速');
  assert.equal(desktopModelLabel({ id: 'pro' }), '专业');
  assert.equal(desktopModelLabel({ value: 'pro' }, 'en'), 'Professional');
  assert.equal(desktopModelLabel({ value: 'future', label: 'Future model' }), 'Future model');
});
test('tables use regular smaller type and substantial padding, without a grid', () => {
  const css = read('desktop/desktop.css');
  assert.match(css, /font-size: 13px; line-height: 1\.8/);
  assert.match(css, /padding: 14px 16px; border: 0; border-bottom: 1px/);
  assert.match(css, /white-space: normal; overflow-wrap: anywhere/);
});
test('long user messages collapse at four lines and every turn owns sticky positioning', async () => {
  const layout = await import('../../myfund-web/src/lib/chatStreamLayout.js');
  assert.equal(layout.USER_MESSAGE_SUMMARY_LINES, 4);
  assert.equal(layout.USER_MESSAGE_COLLAPSE_LINE_THRESHOLD, 4);
  assert.match(read('styles/components.css'), /\.chat-turn \.msg-user\s*\{\s*position: sticky/);
  assert.match(read('components/ChatStream.jsx'), /handleOutsidePointerDown/);
});
test('production build excludes the development-only local UI fixture', () => {
  assert.match(read('App.jsx'), /const DesktopQA = import\.meta\.env\.DEV \?/);
});
test('standalone account columns inherit available desktop height, not the full viewport', () => {
  const css = read('desktop/desktop.css');
  assert.match(css, /html\[data-desktop\] \.account-page\s*\{[^}]*flex: 1 1 0; height: var\(--app-vvh\); min-height: 0; overflow: hidden/);
  assert.match(css, /html\[data-desktop\] \.account-sidebar, html\[data-desktop\] \.account-main\s*\{[^}]*height: 100%; min-height: 0; overflow-y: auto/);
  assert.match(css, /\.account-sidebar > \*\s*\{ flex-shrink: 0/);
  assert.match(css, /@media \(max-width: 700px\)[\s\S]*\.account-main\s*\{ height: auto; flex: 1 1 0/);
});
test('desktop scrollbars retain scrolling without classic tracks or arrow buttons', () => {
  const css = read('desktop/desktop.css');
  assert.match(css, /\*::-webkit-scrollbar\s*\{\s*width: 10px; height: 10px; background: transparent/);
  assert.match(css, /\*::-webkit-scrollbar-corner\s*\{\s*background: transparent; border: 0; box-shadow: none/);
  assert.match(css, /\*::-webkit-scrollbar-button\s*\{\s*display: none; width: 0; height: 0/);
  assert.match(css, /\*:focus-within::-webkit-scrollbar-thumb/);
  assert.match(css, /@media \(forced-colors: active\)[\s\S]*background-color: CanvasText/);
  assert.doesNotMatch(css, /scrollbar-width:\s*none\s*;/);
  assert.match(css, /\.app-main\s*\{[^}]*overflow-y: auto/);
});
test('desktop pages, home and conversation share a viewport-owned content frame', () => {
  const css = read('desktop/desktop.css');
  assert.match(css, /--page-max-width: 1080px/);
  assert.match(css, /--desktop-page-gutter: clamp\(20px, 2\.5vw, 36px\)/);
  assert.match(css, /\.page-wrap,[\s\S]*\.home-hero,[\s\S]*\.template-grid\s*\{[^}]*width: 100%; min-width: 0; max-width: var\(--page-max-width\); margin-inline: auto/);
  assert.match(css, /\.app-main\s*\{[^}]*scrollbar-gutter: stable both-edges/);
  assert.match(css, /\.app-main:has\(\.chat-stream\)\s*\{[^}]*scrollbar-gutter: auto/);
  assert.match(css, /\.chat-messages\s*\{[^}]*padding-inline: var\(--desktop-page-gutter\); scrollbar-gutter: stable both-edges/);
  assert.match(css, /\.chat-messages-content\s*\{[^}]*max-width: var\(--page-max-width\); padding-inline: 0/);
  assert.match(css, /\.chat-context-inline\s*\{[^}]*max-width: var\(--desktop-chat-frame-width\);[^}]*padding-inline: calc\(var\(--desktop-page-gutter\) \+ var\(--desktop-scrollbar-size\)\)/);
  assert.match(css, /\.account-content-section\s*\{[^}]*width: min\(var\(--page-max-width\), 100%\)/);
});
test('page frame fixes preserve the original home and chat input sizing', () => {
  const components = read('styles/components.css');
  const desktop = read('desktop/desktop.css');
  assert.match(components, /\.home-command\s*\{\s*max-width: 860px;\s*margin: 8px auto 0;/);
  assert.match(components, /\.chat-composer\s*\{[^}]*max-width: 880px;[^}]*padding: 8px 32px 28px;/);
  assert.doesNotMatch(desktop, /\.home-command\b/);
  const composerBlocks = [...desktop.matchAll(/([^{}]+)\{([^{}]*)\}/g)]
    .filter(([, selector]) => selector.includes('.chat-composer'));
  assert.ok(composerBlocks.length > 0);
  for (const [, , declarations] of composerBlocks) {
    assert.doesNotMatch(declarations, /(?:^|;)\s*(?:width|max-width|min-width|padding(?:-[\w-]+)?|margin(?:-[\w-]+)?)\s*:/);
  }
});
test('historical home route mounts the conversation and exposes history retry on the first render', () => {
  const source = read('pages/NewTask.jsx');
  assert.match(source, /const inConversation = shouldShowConversation\(\{ urlSessionId: initialSessionId/);
  assert.match(source, /mainClassName=\{inConversation \? 'app-main-chat' : ''\}/);
  assert.match(source, /historyError=\{historyError\}/);
  assert.match(source, /historyLoading=\{historyLoading\}/);
  assert.match(source, /onRetryHistory=\{retryHistory\}/);
  assert.match(source, /restoreCachedSession: false/);
  assert.match(source, /next\.delete\('new'\)/);
  assert.match(read('components/Sidebar.jsx'), /navigate\(`\/\?session=\$\{sid\}&new=1`\)/);
});
