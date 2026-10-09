// Offline native Electron smoke test. All HTTPS requests in this checkout
// session are intercepted; no order, payment or real account is ever created.
const { app, BrowserWindow, Menu } = require('electron');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { createCheckoutBrowser } = require('../../electron/checkout-browser.cjs');
app.setName('MyFund Checkout QA');
app.setPath('userData', fs.mkdtempSync(path.join(os.tmpdir(), 'myfund-checkout-qa-')));
console.log('OFFLINE_CHECKOUT_START');
app.whenReady().then(() => {
  class OfflineWindow extends BrowserWindow {
    constructor(options) {
      super(options);
      this.webContents.session.protocol.handle('https', request => {
        const url = new URL(request.url);
        const page = `<!doctype html><html lang="zh"><meta charset="utf-8"><title>本地测试</title><style>body{font:16px/1.8 system-ui;padding:48px;background:#fafafa;color:#242424}main{max-width:600px;margin:auto}a{display:block;margin:20px 0;color:#1267bb}</style><main><h1>内置充值浏览器 · 离线验收</h1><p>没有访问商户，没有创建订单，没有付款。</p><p>当前测试站点：${url.hostname}</p><p id="security"></p><a href="https://myfund.work/checkout-test">测试允许的 HTTPS 跳转</a><a href="https://example.org/blocked">测试不支持的跳转与失败提示</a><script>document.getElementById('security').textContent = '桌面接口：' + typeof window.myfundDesktop + '；Node 接口：' + typeof require;</script></main></html>`;
        return new Response(page, { headers: { 'content-type': 'text/html; charset=utf-8' } });
      });
      this.webContents.once('did-finish-load', () => {
        const p = this.webContents.getLastWebPreferences();
        assert.equal(p.nodeIntegration, false); assert.equal(p.sandbox, true); assert.equal(p.contextIsolation, true);
        assert.ok(!p.preload); assert.equal(this.webContents.session.getStoragePath(), null);
        console.log('OFFLINE_CHECKOUT_READY: isolated native renderer; all HTTPS intercepted');
      });
    }
  }
  const browser = createCheckoutBrowser({ BrowserWindow: OfflineWindow, Menu, shell: { openExternal: async () => {} } });
  browser.open(undefined, { username: 'qa-only', money: 25 });
}).catch(error => { console.error(error); app.exit(1); });
app.on('window-all-closed', () => app.quit());
