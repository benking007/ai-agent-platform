const { app, BrowserWindow, protocol, ipcMain, safeStorage, shell, Menu } = require('electron');
const fs = require('node:fs/promises');
const path = require('node:path');
const { ORIGIN, CSP, localUrl, assetPath, trustedSender, externalUrl } = require('./security.cjs');
const { SessionVault } = require('./session-vault.cjs');
const { createApiProxy } = require('./api-proxy.cjs');
const { createCheckoutBrowser } = require('./checkout-browser.cjs');
const { createSkillStoreBrowser } = require('./skill-store-browser.cjs');
const { createGoogleLogin } = require('./google-login.cjs');
const { windowChrome, applicationMenu, quitOnLastWindowClosed } = require('./platform.cjs');

// Packaged Windows releases already use MyFund as their user-data directory.
// Keep that identity across the repository rename; never import Swift Keychain tokens.
app.setName('MyFund');
if (process.platform === 'win32') app.setAppUserModelId('work.myfund.windows');

protocol.registerSchemesAsPrivileged([{ scheme: 'app', privileges: { standard: true, secure: true, supportFetchAPI: true, corsEnabled: true, stream: true } }]);
let window;
let createWindow;
const mime = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml', '.png': 'image/png', '.woff2': 'font/woff2', '.json': 'application/json' };

if (!app.requestSingleInstanceLock()) app.quit();
else {
  app.on('second-instance', () => { if (window) { if (window.isMinimized()) window.restore(); window.focus(); } else if (createWindow) void createWindow(); });
  app.on('activate', () => { if (!window && createWindow) void createWindow(); });
  app.whenReady().then(async () => {
    const vault = new SessionVault(app.getPath('userData'), safeStorage);
    await vault.load();
    const googleLogin = createGoogleLogin({ shell, vault, focus: () => {
      if (window && !window.isDestroyed()) { if (window.isMinimized()) window.restore(); window.focus(); }
    } });
    const proxy = createApiProxy(vault, fetch, { beforeAuthSave: () => googleLogin.cancel() });
    const checkoutBrowser = createCheckoutBrowser({ BrowserWindow, Menu, shell });
    const skillStoreBrowser = createSkillStoreBrowser({ BrowserWindow, Menu, shell });
    const root = path.resolve(__dirname, '..', 'dist');
    protocol.handle('app', async request => {
      try {
        if (!localUrl(request.url)) return new Response(null, { status: 403 });
        if (new URL(request.url).pathname.startsWith('/api/')) return await proxy(request);
        if (request.method !== 'GET') return new Response(null, { status: 405 });
        let file = assetPath(request.url, root);
        if (!path.extname(file)) file = path.join(root, 'index.html');
        return new Response(await fs.readFile(file), { headers: { 'content-type': mime[path.extname(file)] || 'application/octet-stream', 'content-security-policy': CSP, 'x-content-type-options': 'nosniff' } });
      } catch { return new Response('无法加载，请重试', { status: 500 }); }
    });
    const checked = fn => (event, ...args) => {
      if (!trustedSender(event, window)) throw new Error('Untrusted IPC sender');
      return fn(...args);
    };
    ipcMain.handle('session:status', checked(() => ({ signedIn: Boolean(vault.token), secureStorage: vault.available() })));
    ipcMain.handle('session:clear', checked(async () => { await googleLogin.cancel(); checkoutBrowser.close(); skillStoreBrowser.close(); return vault.clear(); }));
    ipcMain.handle('auth:google', checked(() => googleLogin.login()));
    ipcMain.handle('auth:google:cancel', checked(() => googleLogin.cancel()));
    ipcMain.handle('auth:google:reopen', checked(() => googleLogin.reopen()));
    ipcMain.handle('skill-store:open', checked(() => skillStoreBrowser.open(window)));
    ipcMain.handle('checkout:open', checked(request => {
      if (!vault.token) throw new Error('Sign in before opening checkout');
      return checkoutBrowser.open(window, request);
    }));
    ipcMain.handle('window:action', checked(action => {
      if (action === 'minimize') window.minimize();
      else if (action === 'maximize') window.isMaximized() ? window.unmaximize() : window.maximize();
      else if (action === 'close') window.close();
      else throw new Error('Invalid action');
    }));
    ipcMain.handle('window:appearance', checked(theme => {
      if (!['light', 'dark'].includes(theme)) throw new Error('Invalid appearance');
      const color = theme === 'dark' ? '#151515' : '#fafafa';
      window.setBackgroundColor(color);
      if (process.platform === 'win32') window.setTitleBarOverlay({ color, symbolColor: theme === 'dark' ? '#eeeeef' : '#242424', height: 42 });
    }));
    ipcMain.handle('external:open', checked(url => {
      if (!externalUrl(url)) throw new Error('External URL not allowed');
      return shell.openExternal(url);
    }));
    const menu = applicationMenu(process.platform);
    Menu.setApplicationMenu(menu ? Menu.buildFromTemplate(menu) : null);
    // Session listeners belong to the profile, not to each reopened Mac window.
    const { session } = require('electron');
    session.defaultSession.setPermissionRequestHandler((_contents, _permission, callback) => callback(false));
    session.defaultSession.setPermissionCheckHandler(() => false);
    session.defaultSession.on('will-download', (_event, item) => {
      item.setSaveDialogOptions({ title: '保存产物', defaultPath: path.join(app.getPath('downloads'), path.basename(item.getFilename())), properties: ['createDirectory', 'showOverwriteConfirmation'] });
    });
    createWindow = async () => {
      if (window && !window.isDestroyed()) { window.focus(); return; }
      window = new BrowserWindow({
        width: 1440, height: 960, minWidth: 980, minHeight: 660,
        title: 'MyFund', backgroundColor: '#fafafa',
        icon: path.join(__dirname, '..', 'assets', 'icon.png'),
        ...windowChrome(process.platform),
        webPreferences: { preload: path.join(__dirname, 'preload.cjs'), contextIsolation: true, sandbox: true, nodeIntegration: false, webSecurity: true, spellcheck: false },
      });
      window.webContents.on('will-attach-webview', event => event.preventDefault());
      window.webContents.setWindowOpenHandler(({ url }) => {
        if (externalUrl(url)) shell.openExternal(url);
        return { action: 'deny' };
      });
      window.webContents.on('will-navigate', (event, url) => { if (!localUrl(url)) { event.preventDefault(); if (externalUrl(url)) shell.openExternal(url); } });
      window.once('closed', () => { window = undefined; void googleLogin.cancel(); checkoutBrowser.close(); skillStoreBrowser.close(); });
      await window.loadURL(ORIGIN + '/');
    };
    await createWindow();
  }).catch(error => { console.error('Desktop startup failed:', error.message); app.quit(); });
  app.on('window-all-closed', () => { if (quitOnLastWindowClosed(process.platform)) app.quit(); });
}
