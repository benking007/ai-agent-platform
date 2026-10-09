const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { windowChrome, applicationMenu, quitOnLastWindowClosed } = require('../electron/platform.cjs');
const read = file => fs.readFileSync(path.join(__dirname, '..', file), 'utf8');

test('Mac uses native traffic lights, Windows retains native caption buttons', () => {
  assert.deepEqual(windowChrome('darwin'), { titleBarStyle: 'hiddenInset', trafficLightPosition: { x: 16, y: 14 } });
  assert.equal(windowChrome('win32').titleBarOverlay.height, 42);
  assert.equal(windowChrome('linux').titleBarStyle, 'default');
});
test('Mac retains native Edit shortcuts and app/window menus, Windows has no redundant menu', () => {
  const menu = applicationMenu('darwin');
  assert.ok(menu.some(item => item.role === 'editMenu'));
  assert.ok(menu.some(item => item.role === 'appMenu'));
  assert.ok(menu.some(item => item.role === 'windowMenu'));
  assert.equal(applicationMenu('win32'), null);
  assert.equal(quitOnLastWindowClosed('darwin'), false);
  assert.equal(quitOnLastWindowClosed('win32'), true);
});
test('shared desktop directly imports the canonical Web App, translations and styles', () => {
  const entry = read('renderer/main.jsx');
  for (const file of ['App.jsx', 'lib/i18n.js', 'styles/components.css']) assert.ok(entry.includes(`../../myfund-web/src/${file}`));
  assert.equal(fs.existsSync(path.join(__dirname, '../renderer/src/pages')), false);
  assert.equal(fs.existsSync(path.join(__dirname, '../../myfund-windows/renderer')), false);
  assert.match(read('vite.config.mjs'), /watch: \{ ignored: \['\*\*\/\.artifacts\/\*\*', '\*\*\/dist\/\*\*'\] \}/);
});
test('published Windows identity survives, Mac does not overwrite native Swift identity', () => {
  assert.match(read('electron/main.cjs'), /app\.setName\('MyFund'\)/);
  assert.match(read('scripts/package-windows.cjs'), /--config.appId=work.myfund.windows/);
  const config = JSON.parse(read('package.json'));
  assert.equal(config.build.appId, 'work.myfund.desktop');
  assert.notEqual(config.build.appId, 'work.myfund.mac');
});
test('Mac traffic-light space and native font preference are scoped to darwin', () => {
  const css = read('../myfund-web/src/desktop/desktop.css');
  assert.match(css, /html\[data-desktop='darwin'\][\s\S]*--font-family: -apple-system/);
  assert.match(css, /html\[data-desktop='darwin'\] \.desktop-titlebar \{ padding: 0 20px 0 88px/);
});
test('release packaging fails closed without signing credentials; previews remain explicitly unsigned', () => {
  const { spawnSync } = require('node:child_process');
  const env = { ...process.env };
  for (const key of ['CSC_LINK', 'CSC_NAME', 'APPLE_ID', 'APPLE_APP_SPECIFIC_PASSWORD', 'APPLE_TEAM_ID']) delete env[key];
  const result = spawnSync(process.execPath, [path.join(__dirname, '../scripts/package-mac-release.cjs')], { env, encoding: 'utf8' });
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /require Developer ID signing/);
  assert.match(read('scripts/package-mac-release.cjs'), /forceCodeSigning=true/);
});
