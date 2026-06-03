const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('electronAPI', {
  parseExplain: (text) => ipcRenderer.invoke('parse-explain', text),
  openFile: () => ipcRenderer.invoke('open-file'),
  saveResult: (content) => ipcRenderer.invoke('save-result', content),
});
