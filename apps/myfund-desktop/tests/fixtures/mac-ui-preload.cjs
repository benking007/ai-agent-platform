const { contextBridge, ipcRenderer } = require('electron');
// No authentication, file access, payment/store launch or main API proxy.
contextBridge.exposeInMainWorld('myfundDesktop', Object.freeze({
  platform: process.platform,
  session: async () => ({ signedIn: false, secureStorage: true }),
  windowAppearance: theme => ipcRenderer.invoke('fixture:appearance', theme),
}));
