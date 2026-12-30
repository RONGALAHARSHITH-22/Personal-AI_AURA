const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('auraDesktop', {
  isDesktop: true,
  getSessionToken: () => ipcRenderer.invoke('aura:get-session-token'),
  setViewMode: (mode) => ipcRenderer.send('aura:set-view-mode', mode),
  setSystemOption: (key, value) => ipcRenderer.send('aura:set-system-option', key, value),
  windowControl: (action) => ipcRenderer.send('aura:window-control', action),
  onEvent: (callback) => {
    const handler = (_event, eventName) => callback(eventName);
    ipcRenderer.on('aura:event', handler);
    return () => ipcRenderer.removeListener('aura:event', handler);
  },
});
