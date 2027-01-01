const { contextBridge, ipcRenderer } = require('electron');

// Synchronously provide dynamic backend handshake config (apiBase, token, port, paths)
const auraConfig = ipcRenderer.sendSync('aura:get-config-sync');

contextBridge.exposeInMainWorld('auraConfig', auraConfig);

contextBridge.exposeInMainWorld('auraDesktop', {
  isDesktop: true,
  getSessionToken: () => ipcRenderer.invoke('aura:get-session-token'),
  getDiagnostics: () => ipcRenderer.invoke('aura:get-diagnostics'),
  markFirstRunComplete: () => ipcRenderer.invoke('aura:mark-first-run-complete'),
  setViewMode: (mode) => ipcRenderer.send('aura:set-view-mode', mode),
  setSystemOption: (key, value) => ipcRenderer.send('aura:set-system-option', key, value),
  windowControl: (action) => ipcRenderer.send('aura:window-control', action),
  onEvent: (callback) => {
    const handler = (_event, eventName) => callback(eventName);
    ipcRenderer.on('aura:event', handler);
    return () => ipcRenderer.removeListener('aura:event', handler);
  },
});
