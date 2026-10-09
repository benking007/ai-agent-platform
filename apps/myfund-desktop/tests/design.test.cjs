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
