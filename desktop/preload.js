// The page's only bridge to the window: focus mode (index.html) fades the window buttons with the rest of the frame.
const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('kote', {
  focus: on => ipcRenderer.send('focus', !!on),
});
