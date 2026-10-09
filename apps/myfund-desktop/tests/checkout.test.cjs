const { test } = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const { CHECKOUT_BASE, checkoutUrl, paymentNavigationAllowed, failurePage, createCheckoutBrowser } = require('../electron/checkout-browser.cjs');
const { SKILL_STORE_URL, storeNavigationAllowed, createSkillStoreBrowser } = require('../electron/skill-store-browser.cjs');

function fixture(options, factory = createCheckoutBrowser) {
  const windows = [], external = [];
  class FakeWindow extends EventEmitter {
    constructor(config) {
      super(); this.config = config; this.focused = 0; this.destroyed = false;
      const session = new EventEmitter();
      session.setPermissionRequestHandler = handler => { session.permissions = handler; };
      session.setPermissionCheckHandler = handler => { session.check = handler; };
      session.clearStorageData = async () => { session.cleared = true; };
      session.clearCache = async () => { session.cacheCleared = true; };
      const contents = new EventEmitter();
      contents.session = session; contents.loads = [];
      contents.loadURL = async url => { contents.loads.push(url); contents.url = url; };
      contents.getURL = () => contents.url;
      contents.stop = () => { contents.stopped = true; };
      contents.setWindowOpenHandler = handler => { contents.popup = handler; };
      contents.navigationHistory = { canGoBack: () => true, goBack: () => { contents.back = true; } };
      this.webContents = contents; windows.push(this);
    }
    isDestroyed() { return this.destroyed; }
    isMinimized() { return this.minimized; }
    restore() { this.minimized = false; }
    focus() { this.focused++; }
    setTitle(title) { this.title = title; }
    setMenu(menu) { this.menu = menu; }
    close() { if (!this.destroyed) { this.destroyed = true; this.emit('closed'); } }
  }
  const parent = { isDestroyed: () => false, focus: () => { parent.focused = true; } };
  const browser = factory({ BrowserWindow: FakeWindow, Menu: { buildFromTemplate: value => value },
    shell: { openExternal: async url => { external.push(url); } } }, options);
  return { windows, external, parent, browser, FakeWindow, open: money => browser.open(parent, { username: 'qa-only', money }) };
}

test('checkout constructs a fixed merchant URL, validates tiers and safely encodes account', () => {
  for (const money of [25, 50, 100]) {
    const url = new URL(checkoutUrl({ username: '测试&money=1', money }));
    assert.equal(url.origin + url.pathname, CHECKOUT_BASE);
    assert.equal(url.searchParams.get('ex'), '测试&money=1');
    assert.equal(url.searchParams.get('money'), String(money));
    assert.equal(url.searchParams.get('gid'), '20096');
  }
  for (const request of [undefined, {}, { money: '25', username: 'qa' }, { money: 1, username: 'qa' },
    { money: 25, username: '' }, { money: 25, username: '\nqa' }, { money: 25, username: 'x'.repeat(129) }]) {
    assert.throws(() => checkoutUrl(request));
  }
});

test('Skill store entry is fixed and cannot receive renderer URL, token or account data', async () => {
  const { SKILLPUBS_STORE_URL } = await import('../../myfund-web/src/lib/skillpubs.js');
  assert.equal(SKILL_STORE_URL, SKILLPUBS_STORE_URL);
  const f = fixture(undefined, createSkillStoreBrowser);
  f.browser.open(f.parent, { url: 'https://evil.test/', username: 'private', token: 'secret' });
  const win = f.windows[0];
  assert.equal(win.webContents.url, SKILL_STORE_URL);
  assert.equal(new URL(win.webContents.url).search, '');
  win.minimized = true; f.browser.open(f.parent);
  assert.equal(f.windows.length, 1); assert.equal(win.focused, 1); assert.equal(win.minimized, false);
  f.browser.close();
});

test('Skill store HTTPS navigation allows merchant/auth domains without arbitrary origins', () => {
  for (const url of [SKILL_STORE_URL, 'https://alipay.com/', 'https://auth.alipay.com/', 'https://myfund.work/']) assert.equal(storeNavigationAllowed(url), true, url);
  for (const url of ['https://alipay.com.evil.test/', 'https://fakealipay.com/', 'http://skillpay.alipay.com/', 'https://u:p@alipay.com/', 'https://alipay.com:444/', 'app://myfund/', 'file:///tmp/x', 'javascript:alert(1)', 'not-url', 'https://evil.test/', 'https://accounts.google.com/']) assert.equal(storeNavigationAllowed(url), false, url);
});

test('Skill store uses independent ephemeral storage and no privileged desktop preload', () => {
  const f = fixture(undefined, createSkillStoreBrowser); f.open();
  const w = f.windows[0], p = w.config.webPreferences;
  assert.match(p.partition, /^myfund-skill-store-/);
  assert.equal(p.preload, undefined); assert.equal(p.nodeIntegration, false);
  assert.equal(p.sandbox, true); assert.equal(p.contextIsolation, true); assert.equal(p.webSecurity, true);
  assert.equal(w.webContents.session.check(), false);
  w.webContents.session.permissions(null, 'camera', allowed => assert.equal(allowed, false));
  assert.equal(w.webContents.popup({ url: 'file:///tmp/x' }).action, 'deny');
  const child = new f.FakeWindow(w.webContents.popup({ url: 'https://auth.alipay.com/' }).overrideBrowserWindowOptions);
  w.webContents.emit('did-create-window', child);
  assert.equal(child.config.webPreferences.partition, p.partition);
  assert.equal(child.config.webPreferences.preload, undefined);
  f.browser.close();
  assert.equal(child.isDestroyed(), true); assert.equal(w.webContents.session.cleared, true);
  assert.equal(w.webContents.session.cacheCleared, true); assert.equal(f.parent.focused, true);
  f.open(); assert.notEqual(f.windows[2].config.webPreferences.partition, p.partition); f.browser.close();
});

test('Skill store failure page has appropriate copy, fixed retry and vetted system fallback', async () => {
  const f = fixture(undefined, createSkillStoreBrowser); f.open();
  const w = f.windows[0], c = w.webContents; let prevented = false;
  c.emit('will-navigate', { url: 'app://myfund/', preventDefault: () => { prevented = true; } });
  assert.equal(prevented, true);
  const html = Buffer.from(c.url.split(',')[1], 'base64').toString();
  assert.match(html, /Skill 商店暂时无法打开/); assert.match(html, /重新打开 Skill 商店/);
  assert.ok(html.includes(SKILL_STORE_URL)); assert.ok(!html.includes('充值')); assert.ok(!html.includes('<script'));
  await w.menu[0].submenu.find(item => item.label === '在系统浏览器打开').click();
  assert.deepEqual(f.external, [SKILL_STORE_URL]);
  w.menu[0].submenu.find(item => item.label === '刷新 Skill 商店').click();
  assert.equal(c.url, SKILL_STORE_URL); f.browser.close();
});

test('Skill store loading timeout recovers, stopping resource loading cancels stale timeout', async () => {
  const f = fixture({ timeoutMs: 5 }, createSkillStoreBrowser); f.open();
  const c = f.windows[0].webContents;
  c.emit('did-start-loading'); c.emit('did-stop-loading');
  await new Promise(resolve => setTimeout(resolve, 15)); assert.equal(c.loads.length, 1);
  c.emit('did-start-loading'); await new Promise(resolve => setTimeout(resolve, 15));
  assert.equal(c.stopped, true); assert.match(c.url, /^data:/); f.browser.close();
});

test('checkout navigation restricts HTTPS destinations, credentials and hostname boundaries', () => {
  for (const url of [CHECKOUT_BASE, 'https://myfund.work/', 'https://cashier.alipay.com/', 'https://pay.tenpay.com/', 'https://wx.tenpay.com/', 'https://weixin.qq.com/']) assert.equal(paymentNavigationAllowed(url), true, url);
  for (const url of ['https://alipay.com.evil.test/', 'https://fakealipay.com/', 'http://alipay.com/', 'https://u:p@alipay.com/', 'https://alipay.com:444/', 'app://myfund/', 'file:///tmp/x', 'javascript:alert(1)', 'not-url', 'https://evil.test/']) assert.equal(paymentNavigationAllowed(url), false, url);
});

test('remote browser has no preload, privileges, persistent storage or app session', () => {
  const f = fixture(); f.open(25); const win = f.windows[0], p = win.config.webPreferences;
  assert.equal(p.preload, undefined); assert.equal(p.nodeIntegration, false);
  assert.equal(p.nodeIntegrationInSubFrames, false); assert.equal(p.webviewTag, false);
  assert.equal(p.contextIsolation, true); assert.equal(p.sandbox, true); assert.equal(p.webSecurity, true);
  assert.match(p.partition, /^myfund-checkout-/); assert.ok(!p.partition.startsWith('persist:'));
  assert.equal(win.webContents.session.check(), false);
  let titlePrevented = false;
  win.emit('page-title-updated', { preventDefault: () => { titlePrevented = true; } }, 'Fake MyFund app');
  assert.equal(titlePrevented, true);
  win.webContents.session.permissions(null, 'notifications', allowed => assert.equal(allowed, false));
  let prevented = false;
  win.webContents.session.emit('will-download', { preventDefault: () => { prevented = true; } });
  assert.equal(prevented, true);
  f.browser.close(); assert.equal(win.webContents.session.cleared, true);
  assert.equal(win.webContents.session.cacheCleared, true); assert.equal(f.parent.focused, true);
  f.open(25); assert.notEqual(f.windows[1].config.webPreferences.partition, p.partition); f.browser.close();
});

test('repeated amount focuses the existing window, different amount cannot create duplicate checkout', () => {
  const f = fixture(); assert.deepEqual(f.open(50), { opened: true });
  f.windows[0].minimized = true; f.open(50); assert.equal(f.windows.length, 1);
  assert.equal(f.windows[0].minimized, false); assert.equal(f.windows[0].focused, 1);
  assert.throws(() => f.open(100)); assert.equal(f.windows.length, 1); f.browser.close();
});

test('navigation errors show a script-free retry page; retry restores loading state', () => {
  const f = fixture(); f.open(25); const w = f.windows[0], c = w.webContents;
  c.emit('did-fail-load', {}, -105, 'name not resolved', '', false);
  assert.equal(c.loads.length, 1);
  c.emit('did-fail-load', {}, -3, 'aborted', '', true); assert.equal(c.loads.length, 1);
  c.emit('did-fail-load', {}, -105, 'name not resolved', '', true);
  assert.ok(c.url.startsWith('data:text/html;base64,'));
  const html = Buffer.from(c.url.split(',')[1], 'base64').toString();
  assert.match(html, /重新加载充值页/); assert.ok(!html.includes('<script'));
  c.emit('will-navigate', { url: checkoutUrl({ username: 'qa-only', money: 25 }), preventDefault: () => assert.fail('valid retry blocked') });
  c.url = checkoutUrl({ username: 'qa-only', money: 25 }); c.emit('did-start-loading');
  assert.match(w.title, /正在加载/); c.emit('did-finish-load'); assert.match(w.title, /by\.1234500000\.com/);
  f.browser.close();
});

test('unsupported redirects and frame navigation cannot reach the privileged app', () => {
  for (const name of ['will-navigate', 'will-redirect', 'will-frame-navigate']) {
    const f = fixture(); f.open(25); let prevented = false;
    f.windows[0].webContents.emit(name, { url: 'app://myfund/', preventDefault: () => { prevented = true; } }, 'app://myfund/');
    assert.equal(prevented, true); assert.match(f.windows[0].webContents.url, /^data:/); f.browser.close();
  }
});

test('load timeout stops navigation, provides retry, and is cancelled when window closes', async () => {
  const f = fixture({ timeoutMs: 5 }); f.open(25); const c = f.windows[0].webContents;
  c.emit('did-start-loading'); await new Promise(resolve => setTimeout(resolve, 15));
  assert.equal(c.stopped, true); assert.match(c.url, /^data:/);
  f.windows[0].menu[0].submenu.find(item => item.label === '刷新充值页').click();
  assert.equal(c.url.startsWith(CHECKOUT_BASE), true);
  c.emit('did-start-loading'); f.browser.close(); const count = c.loads.length;
  await new Promise(resolve => setTimeout(resolve, 15)); assert.equal(c.loads.length, count);
});

test('payment popups share only checkout storage and are limited, guarded and closed with parent', () => {
  const f = fixture(); f.open(25); const c = f.windows[0].webContents;
  assert.equal(c.popup({ url: 'app://myfund/' }).action, 'deny');
  assert.equal(c.popup({ url: 'https://evil.test/' }).action, 'deny');
  for (let i = 0; i < 3; i++) {
    const decision = c.popup({ url: i ? 'https://cashier.alipay.com/' : 'about:blank' });
    assert.equal(decision.action, 'allow');
    assert.equal(decision.overrideBrowserWindowOptions.webPreferences.partition, f.windows[0].config.webPreferences.partition);
    assert.equal(decision.overrideBrowserWindowOptions.webPreferences.preload, undefined);
    const child = new f.FakeWindow(decision.overrideBrowserWindowOptions); c.emit('did-create-window', child);
    assert.ok(child.webContents.listenerCount('will-navigate'));
  }
  assert.equal(c.popup({ url: 'https://alipay.com/' }).action, 'deny');
  f.browser.close(); assert.ok(f.windows.every(w => w.isDestroyed()));
});

test('system-browser fallback uses a vetted URL even on error document', async () => {
  const f = fixture(); f.open(25); const w = f.windows[0];
  w.webContents.emit('did-fail-load', {}, -105, '', '', true);
  await w.menu[0].submenu.find(item => item.label === '在系统浏览器打开').click();
  assert.equal(f.external[0], checkoutUrl({ username: 'qa-only', money: 25 }));
  const html = Buffer.from(failurePage('https://x.test/?q="<script>').split(',')[1], 'base64').toString();
  assert.ok(html.includes('&quot;&lt;script&gt;')); assert.ok(!html.includes('<script>')); f.browser.close();
});
