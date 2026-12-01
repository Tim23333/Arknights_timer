import { contextBridge, ipcRenderer } from 'electron';

// The renderer can request this one user-mediated desktop operation.
contextBridge.exposeInMainWorld('breezeDesktop', {
  enemyMini: (action:'status'|'close'|'lock'|'opacity'|'hit-area'|'detail', value?:unknown) => ipcRenderer.invoke('breeze:enemy-mini', action, value),
  onEnemyMiniInput: (callback:(input:{type:'wheel'|'contextmenu';x:number;y:number;deltaY?:number}) => void) => {
    const listener = (_event:Electron.IpcRendererEvent, input:{type:'wheel'|'contextmenu';x:number;y:number;deltaY?:number}) => callback(input);
    ipcRenderer.on('breeze:enemy-mini-input', listener);
    return () => ipcRenderer.removeListener('breeze:enemy-mini-input', listener);
  },
  onEnemyMiniState: (callback:(state:{locked:boolean;opacity:number;alwaysOnTop:boolean}) => void) => {
    const listener = (_event:Electron.IpcRendererEvent, state:{locked:boolean;opacity:number;alwaysOnTop:boolean}) => callback(state);
    ipcRenderer.on('breeze:enemy-mini-state', listener);
    return () => ipcRenderer.removeListener('breeze:enemy-mini-state', listener);
  },
  miniWindow: (action: 'open' | 'status' | 'ignore' | 'interact') => ipcRenderer.invoke('breeze:mini', action),
  onMiniState: (callback: (state: {open: boolean; passthrough: boolean}) => void) => {
    const listener = (_event: Electron.IpcRendererEvent, state: {open: boolean; passthrough: boolean}) => callback(state);
    ipcRenderer.on('breeze:mini-state', listener);
    return () => ipcRenderer.removeListener('breeze:mini-state', listener);
  },
  pickAdbExecutable: (): Promise<string | null> => ipcRenderer.invoke('breeze:pick-adb'),
  dataTools: (action: string) => ipcRenderer.invoke('breeze:data-tools', action),
});
