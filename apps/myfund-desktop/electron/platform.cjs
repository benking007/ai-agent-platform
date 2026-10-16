'use strict';

// Small OS adapters. Business state and rendering never branch by platform here.
function windowChrome(platform) {
  if (platform === 'darwin') return { titleBarStyle: 'hiddenInset', trafficLightPosition: { x: 16, y: 14 } };
  if (platform === 'win32') return { titleBarStyle: 'hidden', titleBarOverlay: { color: '#fafafa', symbolColor: '#242424', height: 42 } };
  return { titleBarStyle: 'default' };
}

function applicationMenu(platform) {
  if (platform !== 'darwin') return null;
  return [
    { role: 'appMenu' },
    { role: 'editMenu' },
    { label: '显示', submenu: [{ role: 'resetZoom' }, { role: 'zoomIn' }, { role: 'zoomOut' }, { type: 'separator' }, { role: 'togglefullscreen' }] },
    { role: 'windowMenu' },
  ];
}

function quitOnLastWindowClosed(platform) { return platform !== 'darwin'; }

// After system-browser sign-in the app is in the background. macOS ignores
// BrowserWindow.focus() for an inactive app; Windows foreground-lock may refuse
// it, so flash the taskbar button until the user switches back.
function bringToFront(window, app, platform) {
  if (!window || window.isDestroyed()) return;
  if (window.isMinimized()) window.restore();
  if (platform === 'darwin') app.focus({ steal: true });
  window.show();
  window.focus();
  if (platform === 'win32' && !window.isFocused()) {
    window.flashFrame(true);
    window.once('focus', () => { if (!window.isDestroyed()) window.flashFrame(false); });
  }
}
module.exports = { windowChrome, applicationMenu, quitOnLastWindowClosed, bringToFront };
