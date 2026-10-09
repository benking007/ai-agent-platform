// Dev-only native usability fixture. Never bundled into a release.
const { app, BrowserWindow, Menu, ipcMain } = require('electron');
const path = require('node:path');
const fs = require('node:fs');
const { windowChrome, applicationMenu } = require('../../electron/platform.cjs');
app.setPath('userData', fs.mkdtempSync(path.join(require('node:os').tmpdir(), 'myfund-native-ui-')));
app.whenReady().then(async () => {
  const menu = applicationMenu(process.platform);
  Menu.setApplicationMenu(menu ? Menu.buildFromTemplate(menu) : null);
  const window = new BrowserWindow({ width: 1440, height: 960, minWidth: 980, minHeight: 660,
    title: 'MyFund · 共享界面验收（无业务调用）', ...windowChrome(process.platform),
    webPreferences: { preload: path.join(__dirname, 'mac-ui-preload.cjs'), sandbox: true, contextIsolation: true, nodeIntegration: false },
  });
  ipcMain.handle('fixture:appearance', (event, theme) => {
    if (event.sender !== window.webContents || !['light', 'dark'].includes(theme)) throw new Error('Invalid fixture sender/theme');
    window.setBackgroundColor(theme === 'dark' ? '#151515' : '#fafafa');
  });
  window.webContents.session.setPermissionRequestHandler((_contents, _permission, callback) => callback(false));
  window.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  window.webContents.on('will-navigate', event => event.preventDefault());
  await window.loadURL('http://127.0.0.1:5182/desktop-qa');
});
app.on('window-all-closed', () => app.quit());
