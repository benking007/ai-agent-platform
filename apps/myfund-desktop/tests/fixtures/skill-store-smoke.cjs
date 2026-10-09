// Native public-shop loading check. No login, purchase, wallet authorization
// or application session is used. --offline intercepts every HTTPS request.
const { app, BrowserWindow, Menu, shell } = require('electron');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const assert = require('node:assert/strict');
const { createSkillStoreBrowser } = require('../../electron/skill-store-browser.cjs');
const offline = process.argv.includes('--offline');
app.setName('MyFund Skill Store QA');
app.setPath('userData', fs.mkdtempSync(path.join(os.tmpdir(), 'myfund-store-qa-')));
app.whenReady().then(() => {
  class StoreWindow extends BrowserWindow {
    constructor(options) {
      super(options);
      if (offline) this.webContents.session.protocol.handle('https', request => new Response(`<!doctype html><html lang="zh"><meta charset="utf-8"><style>body{font:16px/1.8 system-ui;padding:48px;background:#fafafa}a{display:block;margin:24px 0}</style><h1>内置 Skill 商店 · 离线验收</h1><p>没有访问商店，没有登录，没有购买。</p><p>当前测试站点：${new URL(request.url).hostname}</p><p id="security"></p><a href="https://auth.alipay.com/test">测试允许的商店跳转</a><a href="https://example.org/blocked">测试未知地址拦截</a><script>document.getElementById('security').textContent='桌面接口：'+typeof window.myfundDesktop+'；Node 接口：'+typeof require;</script></html>`, { headers: { 'content-type': 'text/html; charset=utf-8' } }));
      this.webContents.on('did-finish-load', () => {
        try {
          const prefs = this.webContents.getLastWebPreferences();
          assert.equal(prefs.nodeIntegration, false); assert.equal(prefs.sandbox, true);
          assert.equal(prefs.contextIsolation, true); assert.ok(!prefs.preload);
          assert.equal(this.webContents.session.getStoragePath(), null);
          console.log('STORE_LOADED', offline ? 'offline' : 'public', this.webContents.getURL());
        } catch (error) { console.error(error); app.exit(1); }
      });
      this.webContents.on('did-fail-load', (_event, code, message, url, main) => {
        if (main) console.log('STORE_LOAD_ERROR', code, message, url);
      });
    }
  }
  const browser = createSkillStoreBrowser({ BrowserWindow: StoreWindow, Menu, shell });
  browser.open();
}).catch(error => { console.error(error); app.exit(1); });
app.on('window-all-closed', () => app.quit());
