'use strict';

const path = require('node:path');
const { app, BrowserWindow, Menu, shell, session } = require('electron');
const {
  APP_URL,
  API_BASE_URL,
  API_HEALTH_URL,
  classifyNavigation,
} = require('./navigation.cjs');

const APP_TITLE = 'MyFund · AI 财富助手';
const OFFLINE_PAGE = path.join(__dirname, 'offline.html');
let mainWindow;

app.setName('MyFund');

function openExternalIfSafe(rawUrl) {
  if (classifyNavigation(rawUrl) !== 'external') return;
  void shell.openExternal(rawUrl).catch(() => {});
}

function routeTopLevelNavigation(event, rawUrl) {
  const decision = classifyNavigation(rawUrl);
  if (decision === 'in-app') return;

  event.preventDefault();
  if (decision === 'external') openExternalIfSafe(rawUrl);
}

function installApplicationMenu() {
  const template = [
    {
      label: 'MyFund',
      submenu: [
        { label: '关于 MyFund', click: () => shell.openExternal(APP_URL) },
        { type: 'separator' },
        { role: 'quit', label: '退出 MyFund' },
      ],
    },
    {
      label: '编辑',
      submenu: [
        { role: 'undo', label: '撤销' },
        { role: 'redo', label: '重做' },
        { type: 'separator' },
        { role: 'cut', label: '剪切' },
        { role: 'copy', label: '复制' },
        { role: 'paste', label: '粘贴' },
        { role: 'selectAll', label: '全选' },
      ],
    },
    {
      label: '视图',
      submenu: [
        { label: '重新加载', accelerator: 'CmdOrCtrl+R', click: () => mainWindow?.webContents.reload() },
        { label: '后退', accelerator: 'Alt+Left', click: () => { if (mainWindow?.webContents.canGoBack()) mainWindow.webContents.goBack(); } },
        { label: '前进', accelerator: 'Alt+Right', click: () => { if (mainWindow?.webContents.canGoForward()) mainWindow.webContents.goForward(); } },
        { type: 'separator' },
        { role: 'resetZoom', label: '重置缩放' },
        { role: 'zoomIn', label: '放大' },
        { role: 'zoomOut', label: '缩小' },
        { role: 'togglefullscreen', label: '全屏' },
      ],
    },
    {
      label: '帮助',
      submenu: [
        { label: '打开 MyFund 官网', click: () => shell.openExternal(APP_URL) },
        { label: '检查 API 状态', click: () => shell.openExternal(API_HEALTH_URL) },
        { label: `API: ${API_BASE_URL}`, enabled: false },
      ],
    },
  ];
  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}

function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1460,
    height: 960,
    minWidth: 960,
    minHeight: 640,
    show: false,
    title: APP_TITLE,
    backgroundColor: '#f8f8f7',
    autoHideMenuBar: false,
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webSecurity: true,
    },
  });

  mainWindow.once('ready-to-show', () => mainWindow?.show());
  mainWindow.on('page-title-updated', (event) => {
    event.preventDefault();
    mainWindow?.setTitle(APP_TITLE);
  });

  mainWindow.webContents.on('will-navigate', routeTopLevelNavigation);
  mainWindow.webContents.on('will-redirect', routeTopLevelNavigation);
  mainWindow.webContents.on('will-attach-webview', (event) => event.preventDefault());
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    const decision = classifyNavigation(url);
    if (decision === 'in-app') {
      void mainWindow?.loadURL(url);
    } else if (decision === 'external') {
      openExternalIfSafe(url);
    }
    return { action: 'deny' };
  });

  mainWindow.webContents.on('did-fail-load', (_event, errorCode, _description, _validatedUrl, isMainFrame) => {
    if (!isMainFrame || errorCode === -3 || mainWindow?.webContents.getURL().startsWith('file:')) return;
    void mainWindow?.loadFile(OFFLINE_PAGE);
  });

  void mainWindow.loadURL(APP_URL);
  mainWindow.on('closed', () => { mainWindow = undefined; });
}

app.whenReady().then(() => {
  const appSession = session.defaultSession;
  appSession.setPermissionRequestHandler((_webContents, _permission, callback) => callback(false));
  appSession.setPermissionCheckHandler(() => false);
  installApplicationMenu();
  createWindow();

  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow();
  });
});

app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') app.quit();
});
