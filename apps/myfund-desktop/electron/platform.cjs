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
module.exports = { windowChrome, applicationMenu, quitOnLastWindowClosed };
