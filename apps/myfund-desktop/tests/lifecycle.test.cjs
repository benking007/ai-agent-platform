const { test } = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const { readFileSync } = require('node:fs');
const path = require('node:path');
const { runInNewContext } = require('node:vm');

async function boot(platform) {
  const app = new EventEmitter(), profile = new EventEmitter();
  const windows = [], handlers = new Map(), menus = [], vaults = [];
  let quit = 0, cancelled = 0, googleOptions;
  app.setName = value => { app.name = value; };
  app.setAppUserModelId = value => { app.appId = value; };
  app.requestSingleInstanceLock = () => true;
  app.whenReady = () => Promise.resolve();
  app.getPath = key => '/fixture/' + key;
  app.quit = () => { quit++; };
  profile.setPermissionRequestHandler = handler => { profile.permission = handler; };
  profile.setPermissionCheckHandler = handler => { profile.permissionCheck = handler; };
  class FakeWindow extends EventEmitter {
    constructor(options) {
      super(); this.options = options; this.webContents = new EventEmitter(); this.webContents.session = profile;
      this.webContents.setWindowOpenHandler = handler => { this.popup = handler; };
      windows.push(this);
    }
    loadURL(url) { this.url = url; return Promise.resolve(); }
    isDestroyed() { return false; }
    isMinimized() { return false; }
    focus() { this.focused = true; }
    show() { this.shown = true; }
    isFocused() { return Boolean(this.focused && this.foreground); }
    flashFrame(value) { this.flashing = value; }
    close() { this.emit('closed'); }
  }
  class Vault {
    constructor(location) { this.location = location; vaults.push(this); }
    async load() {}
    available() { return true; }
  }
  const electron = { app, BrowserWindow: FakeWindow, session: { defaultSession: profile },
    protocol: { registerSchemesAsPrivileged() {}, handle() {} }, safeStorage: {}, shell: {},
    ipcMain: { handle: (name, handler) => handlers.set(name, handler) },
    Menu: { buildFromTemplate: value => value, setApplicationMenu: value => menus.push(value) } };
  const dirname = path.join(__dirname, '../electron');
  const overrides = {
    electron, './session-vault.cjs': { SessionVault: Vault },
    './google-login.cjs': { createGoogleLogin: options => { googleOptions = options; return { cancel: async () => { cancelled++; } }; } },
    './api-proxy.cjs': { createApiProxy: () => async () => {} },
    './checkout-browser.cjs': { createCheckoutBrowser: () => ({ close() {} }) },
    './skill-store-browser.cjs': { createSkillStoreBrowser: () => ({ close() {} }) },
    './security.cjs': { ...require('../electron/security.cjs'), trustedSender: (event, window) => event.sender === window?.webContents },
  };
  runInNewContext(readFileSync(path.join(dirname, 'main.cjs'), 'utf8'), {
    __dirname: dirname, process: { platform }, console, fetch: async () => {},
    require: id => overrides[id] || (id.startsWith('./') ? require(path.join(dirname, id)) : require(id)),
  });
  await new Promise(resolve => setImmediate(resolve));
  return { app, profile, windows, handlers, menus, vaults, quit: () => quit, cancelled: () => cancelled, google: () => googleOptions };
}

test('actual Mac main-process wiring reopens after close without duplicating vault, IPC or session listeners', async () => {
  const f = await boot('darwin');
  assert.equal(f.windows.length, 1);
  assert.equal(f.windows[0].url, 'app://myfund/');
  f.windows[0].close(); f.app.emit('window-all-closed');
  assert.equal(f.quit(), 0);
  assert.equal(f.cancelled(), 1);
  f.app.emit('activate'); await new Promise(resolve => setImmediate(resolve));
  assert.equal(f.windows.length, 2);
  assert.equal(f.vaults.length, 1);
  assert.equal(f.profile.listenerCount('will-download'), 1);
  const status = f.handlers.get('session:status');
  assert.throws(() => status({ sender: f.windows[0].webContents }), /Untrusted/);
  assert.equal(status({ sender: f.windows[1].webContents }).signedIn, false);
  let prevented = false;
  f.windows[1].webContents.emit('will-attach-webview', { preventDefault: () => { prevented = true; } });
  assert.equal(prevented, true);
});
test('actual Windows main-process wiring retains exit-on-close and published app identity', async () => {
  const f = await boot('win32');
  assert.equal(f.app.name, 'MyFund');
  assert.equal(f.app.appId, 'work.myfund.windows');
  assert.equal(f.menus[0], null);
  f.windows[0].close(); f.app.emit('window-all-closed');
  assert.equal(f.quit(), 1);
});
for (const platform of ['darwin', 'win32']) {
  test(`${platform} exposes Google sign-in IPC and returns to the app after browser authorization`, async () => {
    const f = await boot(platform);
    for (const name of ['auth:google', 'auth:google:cancel', 'auth:google:reopen']) assert.equal(typeof f.handlers.get(name), 'function');
    const steals = []; f.app.focus = options => { steals.push(options); };
    f.google().focus();
    const [window] = f.windows;
    assert.equal(window.shown, true); assert.equal(window.focused, true);
    assert.deepEqual(steals, platform === 'darwin' ? [{ steal: true }] : []);
    assert.equal(window.flashing, platform === 'win32' ? true : undefined);
    if (platform === 'win32') { window.emit('focus'); assert.equal(window.flashing, false); }
  });
}
test('Google sign-in needs no custom protocol or loopback server on either platform', () => {
  const config = JSON.parse(readFileSync(path.join(__dirname, '../package.json'), 'utf8')).build;
  assert.equal(config.protocols, undefined);
  assert.ok(config.files.includes('electron/**/*'));
  const main = readFileSync(path.join(__dirname, '../electron/main.cjs'), 'utf8');
  assert.doesNotMatch(main, /setAsDefaultProtocolClient|open-url|createServer/);
  const preload = readFileSync(path.join(__dirname, '../electron/preload.cjs'), 'utf8');
  for (const call of ["loginGoogle: () => ipcRenderer.invoke('auth:google')", "cancelGoogleLogin: () => ipcRenderer.invoke('auth:google:cancel')",
    "reopenGoogleLogin: () => ipcRenderer.invoke('auth:google:reopen')"]) assert.ok(preload.includes(call));
});
