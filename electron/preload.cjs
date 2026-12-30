const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('auraDesktop', {
  isDesktop: true,
  getSessionToken: () => ipcRenderer.invoke('aura:get-session-token'),
  setOverlayMode: (enabled) => ipcRenderer.invoke('aura:set-overlay-mode', enabled),
  setIgnoreMouseEvents: (ignore) => ipcRenderer.send('aura:set-ignore-mouse', ignore),
  windowControl: (action) => ipcRenderer.send('aura:window-control', action),
  onOverlayModeChanged: (callback) => {
    const handler = (_event, enabled) => callback(enabled);
    ipcRenderer.on('aura:overlay-changed', handler);
    return () => ipcRenderer.removeListener('aura:overlay-changed', handler);
  },
});
