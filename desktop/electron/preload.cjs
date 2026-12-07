const { contextBridge, ipcRenderer } = require('electron');
contextBridge.exposeInMainWorld('smarttestDesktop', Object.freeze({
  isDesktop: true,
  token: process.env.SMARTTEST_DESKTOP_TOKEN || '',
  selectProject: () => ipcRenderer.invoke('smarttest:select-project'),
}));
