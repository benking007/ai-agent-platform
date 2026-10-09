const { contextBridge, ipcRenderer } = require('electron');
contextBridge.exposeInMainWorld('myfundDesktop', Object.freeze({
  platform: process.platform,
  session: () => ipcRenderer.invoke('session:status'),
  logout: () => ipcRenderer.invoke('session:clear'),
  windowAction: action => ipcRenderer.invoke('window:action', action),
  windowAppearance: theme => ipcRenderer.invoke('window:appearance', theme),
  openExternal: url => ipcRenderer.invoke('external:open', url),
  openCheckout: request => ipcRenderer.invoke('checkout:open', request),
  openSkillStore: () => ipcRenderer.invoke('skill-store:open'),
  loginGoogle: () => ipcRenderer.invoke('auth:google'),
  cancelGoogleLogin: () => ipcRenderer.invoke('auth:google:cancel'),
  reopenGoogleLogin: () => ipcRenderer.invoke('auth:google:reopen'),
}));
