import {contextBridge, ipcRenderer} from 'electron';

type ClockSettings = {locked:boolean; opacity:number; shortcutAvailable:boolean};
contextBridge.exposeInMainWorld('timerWindow', {
  control: (action:'status'|'lock'|'opacity'|'close',value?:boolean|number) =>
    ipcRenderer.invoke('breeze:timer-window',action,value),
  subscribe: (callback:(settings:ClockSettings)=>void) => {
    const listener=(_event:Electron.IpcRendererEvent,settings:ClockSettings) => callback(settings);
    ipcRenderer.on('breeze:timer-state',listener);
    return () => ipcRenderer.removeListener('breeze:timer-state',listener);
  },
});
