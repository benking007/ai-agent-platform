const { randomUUID } = require('node:crypto');
const escape = value => String(value).replace(/[&<>"']/g, char => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[char]);
function failurePage(url, { title = '充值页面暂时无法打开', retry = '重新加载充值页',
  description = '可能是网络异常、页面加载超时，或支付服务跳转到了尚未支持的地址。没有据此判断付款成功或失败。',
  note = '付款是否完成，请以支付平台与账户点数记录为准。' } = {}) {
  const html = `<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"><title>${escape(title)}</title><style>body{margin:0;padding:56px;font:15px/1.8 'Segoe UI','Microsoft YaHei UI',sans-serif;color:#303236;background:#fafafa}main{max-width:560px;margin:8vh auto}h1{font-size:24px;font-weight:600}p{color:#73767b}a{display:inline-block;padding:10px 24px;background:#151515;color:white;text-decoration:none;border-radius:24px}</style><main><h1>${escape(title)}</h1><p>${escape(description)}</p><a href="${escape(url)}">${escape(retry)}</a><p>也可从窗口的「浏览」菜单选择「在系统浏览器打开」。${escape(note)}</p></main></html>`;
  return 'data:text/html;base64,' + Buffer.from(html).toString('base64');
}
// Profiles are fixed main-process configuration, never supplied by the renderer.
function createIsolatedBrowser({ BrowserWindow, Menu, shell }, {
  urlForRequest, allowedNavigation, label, partitionPrefix, errorPage,
  reloadLabel, differentRequestMessage, timeoutMs = 20000, width = 920,
}) {
  let active = null;
  return {
    open(parent, request) {
      const url = urlForRequest(request);
      if (!allowedNavigation(url)) throw new Error('Invalid browser entry');
      if (active && !active.window.isDestroyed()) {
        if (active.url !== url) throw new Error(differentRequestMessage || 'Close the existing browser first');
        if (active.window.isMinimized()) active.window.restore();
        active.window.focus(); return { opened: true };
      }
      const partition = partitionPrefix + randomUUID();
      const preferences = { partition, contextIsolation: true, sandbox: true, nodeIntegration: false,
        nodeIntegrationInSubFrames: false, webSecurity: true, webviewTag: false };
      const rootWindow = new BrowserWindow({ parent, width, height: 800, minWidth: 640, minHeight: 480,
        title: `${label} · MyFund`, backgroundColor: '#fafafa', webPreferences: preferences });
      active = { window: rootWindow, url };
      const children = new Set();
      const session = rootWindow.webContents.session;
      session.setPermissionRequestHandler((_contents, _permission, callback) => callback(false));
      session.setPermissionCheckHandler(() => false);
      session.on('will-download', event => event.preventDefault());
      const secureWindow = win => {
        const contents = win.webContents;
        let timer, showingFailure = false;
        const clearTimer = () => { clearTimeout(timer); timer = undefined; };
        const fail = () => {
          clearTimer();
          if (win.isDestroyed() || showingFailure) return;
          showingFailure = true;
          win.setTitle(`${errorPage.title} · MyFund`);
          contents.loadURL(failurePage(url, errorPage)).catch(() => {});
        };
        const start = () => {
          showingFailure = false;
          contents.loadURL(url).catch(error => { if (error.code !== 'ERR_ABORTED') fail(); });
        };
        const guard = (event, destination = event.url) => {
          if (!allowedNavigation(destination)) { event.preventDefault(); fail(); }
          else if (event.isMainFrame !== false) showingFailure = false;
        };
        contents.on('will-navigate', guard);
        contents.on('will-redirect', guard);
        contents.on('will-frame-navigate', event => {
          if (!allowedNavigation(event.url) && event.url !== 'about:blank') { event.preventDefault(); fail(); }
        });
        contents.on('will-attach-webview', event => event.preventDefault());
        win.on('page-title-updated', event => event.preventDefault());
        contents.on('did-start-loading', () => {
          if (showingFailure) return;
          clearTimer(); win.setTitle(`正在加载${label} · MyFund`);
          timer = setTimeout(() => { contents.stop(); fail(); }, timeoutMs);
        });
        contents.on('did-finish-load', () => {
          clearTimer();
          if (!showingFailure && allowedNavigation(contents.getURL())) win.setTitle(`${label} · ${new URL(contents.getURL()).hostname} · MyFund`);
        });
        contents.on('did-stop-loading', clearTimer);
        contents.on('did-fail-load', (_event, code, _description, _validatedUrl, isMainFrame) => {
          if (isMainFrame && code !== -3) fail();
        });
        contents.on('render-process-gone', fail);
        contents.setWindowOpenHandler(({ url: target }) => {
          if (children.size >= 3 || (target !== 'about:blank' && !allowedNavigation(target))) return { action: 'deny' };
          return { action: 'allow', overrideBrowserWindowOptions: { parent: rootWindow, width, height: 800,
            autoHideMenuBar: false, webPreferences: { ...preferences, preload: undefined } } };
        });
        contents.on('did-create-window', child => {
          children.add(child); secureWindow(child);
          child.once('closed', () => children.delete(child));
        });
        win.setMenu(Menu.buildFromTemplate([{ label: '浏览', submenu: [
          { label: '返回', accelerator: 'Alt+Left', click: () => {
            if (!showingFailure && contents.navigationHistory.canGoBack()) contents.navigationHistory.goBack();
          } },
          { label: reloadLabel, accelerator: 'CmdOrCtrl+R', click: start },
          { label: '在系统浏览器打开', click: () => {
            const current = contents.getURL();
            shell.openExternal(allowedNavigation(current) ? current : url).catch(fail);
          } },
          { type: 'separator' }, { label: '关闭', role: 'close' },
        ] }]));
        win.once('closed', clearTimer);
        return start;
      };
      const start = secureWindow(rootWindow);
      rootWindow.once('closed', () => {
        for (const child of children) if (!child.isDestroyed()) child.close();
        if (active?.window === rootWindow) active = null;
        session.clearStorageData().catch(() => {}); session.clearCache().catch(() => {});
        if (parent && !parent.isDestroyed()) parent.focus();
      });
      start(); return { opened: true };
    },
    close() { if (active && !active.window.isDestroyed()) active.window.close(); },
  };
}
module.exports = { createIsolatedBrowser, failurePage };
